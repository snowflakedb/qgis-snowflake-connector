import copy
import re
import typing
from qgis.core import (
    NULL,
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsDataProvider,
    QgsError,
    QgsFeature,
    QgsFeatureIterator,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsMessageLog,
    QgsRectangle,
    QgsVectorDataProvider,
    QgsWkbTypes,
    QgsGeometry,
)
from qgis.PyQt.QtCore import QDate, QDateTime, QMetaType, QTime, QVariant

from .sf_feature_iterator import SFFeatureIterator

from ..helpers.data_base import (
    alter_table_add_columns,
    alter_table_drop_columns,
    check_column_has_duplicates,
    check_from_clause_exceeds_size,
    delete_table_features,
    get_cheap_row_count,
    get_declared_primary_key,
    get_next_primary_key_value,
    insert_table_features,
    limit_size_for_type,
    update_table_attributes,
    update_table_geometries,
)

from .sf_feature_source import SFFeatureSource

from ..helpers.utils import (
    get_authentification_information,
    get_or_create_connection_authcfg,
    get_qsettings,
    set_uri_filter,
)
from ..managers.sf_connection_manager import SFConnectionManager, build_op_tag

from ..helpers.wrapper import parse_uri
from ..helpers.sql import (
    identifiers_equal,
    quote_identifier,
    quote_literal,
    qualified_table_name,
    sql_statement_is_read_only,
)
from ..helpers.expression_compiler import compile_expression_to_sql
from ..helpers.mappings import (
    SNOWFLAKE_METADATA_TYPE_CODE_DICT,
    create_qgs_field,
    map_numeric_type,
    mapping_geometry_type_to_dimension,
    mapping_multi_single_to_geometry_type,
    mapping_snowflake_qgis_geometry,
)


class SFVectorDataProvider(QgsVectorDataProvider):
    """The general VectorDataProvider, which can be extended based on column type"""

    def __init__(
        self,
        uri="",
        providerOptions=QgsDataProvider.ProviderOptions(),
        flags=QgsDataProvider.ReadFlags(),
    ):
        super().__init__(uri)
        self._features = []
        self._features_loaded = False
        self._is_valid = False
        self._uri = uri
        self._wkb_type = None
        self._extent = None
        self._column_geom = None
        # Default so createProvider() can inspect an invalid provider whose URI
        # failed to parse (the early return below skips parse_uri's assignment).
        self._geo_column_type = None
        self._fields = None
        self._feature_count = None
        # (field index, "MIN"/"MAX") -> value computed in Snowflake; cleared by
        # reloadData().
        self._minmax_cache = {}
        self.filter_where_clause = None
        # Original QGIS expression for the layer definition query (#138). The
        # compiled Snowflake predicate lives in filter_where_clause; only the
        # expression text is persisted in the URI so project reopen can
        # recompile it safely.
        self._subset_expression_raw = None
        self._load_all_rows = False
        self._extent_mode = False
        # Last map-extent fetch cache: same render rectangle + filter reuses
        # the previous result without another warehouse round-trip.
        self._extent_cache_key = None
        self._extent_cache_features = []
        # SNOW-3712083: cache for the "is the URI-supplied primary_key actually
        # unique?" check (None = not yet computed).
        self._primary_key_is_valid = None
        try:
            (
                self._connection_name,
                self._sql_query,
                self._schema_name,
                self._table_name,
                self._srid,
                self._column_geom,
                self._geometry_type,
                self._geo_column_type,
                self._primary_key,
                self._load_all_rows,
                self._single_geom_layer,
                self._extent_mode,
                subset_filter,
            ) = parse_uri(uri)
            self._subset_expression_raw = subset_filter or None

        except Exception as e:
            message = f"URI parse error: {e}"
            QgsMessageLog.logMessage(
                f"Provider init failed: {message}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
            self.pushError(message)
            self.setError(QgsError(message, "Snowflake"))
            self._is_valid = False
            return

        if self._srid:
            self._crs = QgsCoordinateReferenceSystem.fromEpsgId(int(self._srid))
        else:
            self._crs = QgsCoordinateReferenceSystem()

        self._settings = get_qsettings()
        self._context_information = {
            "connection_name": self._connection_name,
        }
        if self._schema_name:
            self._context_information["schema_name"] = self._schema_name
        if self._table_name:
            self._context_information["table_name"] = self._table_name
        self._auth_information = get_authentification_information(
            self._settings, self._context_information["connection_name"]
        )
        if self._auth_information.get("database"):
            self._context_information["database_name"] = self._auth_information["database"]

        self._is_limited_unordered = False

        try:
            self.connect_database()
            if self._sql_query and not self._table_name:
                if not sql_statement_is_read_only(self._sql_query):
                    message = (
                        "Custom SQL query layers must be read-only SELECT-style "
                        "statements; refusing to load the layer."
                    )
                    QgsMessageLog.logMessage(
                        message,
                        "Snowflake Plugin",
                        Qgis.MessageLevel.Critical,
                    )
                    self.pushError(message)
                    self.setError(QgsError(message, "Snowflake"))
                    self._is_valid = False
                    return
                self._from_clause = f"({self._sql_query})"
                # SNOW-3712076: a custom sql_query layer must still be row-capped so
                # a malicious project file cannot force an unbounded fetch (client
                # OOM + uncapped warehouse spend). There is no table to consult for
                # a cheap ROW_COUNT, so probe the wrapped query directly.
                # Map-extent loading skips the probe: each render fetches only the
                # visible rectangle with a per-request LIMIT (#106).
                if self._load_all_rows or self._extent_mode:
                    self._is_limited_unordered = False
                else:
                    limit_size = limit_size_for_type(self._geo_column_type)
                    self._is_limited_unordered = check_from_clause_exceeds_size(
                        from_clause=self._from_clause,
                        context_information=self._context_information,
                        limit_size=limit_size,
                    )
            else:
                # SNOW-3712xxx: fully-qualify the table so COUNT/extent/iteration
                # target the layer's own database.schema.table instead of relying on
                # the session's current schema (a shared connection can be pointed
                # at another schema by a concurrent layer between USE SCHEMA and the
                # SELECT). Fall back to the bare quoted name when db/schema unknown.
                database_name = self._context_information.get("database_name")
                if database_name and self._schema_name:
                    self._from_clause = qualified_table_name(
                        database_name, self._schema_name, self._table_name
                    )
                else:
                    self._from_clause = quote_identifier(self._table_name)
                if self._load_all_rows or self._extent_mode:
                    self._is_limited_unordered = False
                else:
                    limit_size = limit_size_for_type(self._geo_column_type)
                    # A4: try the free INFORMATION_SCHEMA path before falling back
                    # to a blocking COUNT(*). For views / subqueries / tables that
                    # don't expose ROW_COUNT we still pay for the scan, but that's
                    # rare and unavoidable.
                    cheap = get_cheap_row_count(self._context_information)
                    if cheap is not None:
                        self._is_limited_unordered = cheap > limit_size
                    else:
                        self._is_limited_unordered = check_from_clause_exceeds_size(
                            from_clause=self._from_clause,
                            context_information=self._context_information,
                            limit_size=limit_size,
                        )
        except Exception as e:
            message = str(e)
            QgsMessageLog.logMessage(
                f"Provider init failed: {message}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Critical,
            )
            self.pushError(message)
            self.setError(QgsError(message, "Snowflake"))
            self._is_valid = False
            return

        self.get_geometry_column()

        self.setNativeTypes([
            QgsVectorDataProvider.NativeType("Text", "TEXT", QMetaType.Type.QString),
            QgsVectorDataProvider.NativeType("Integer", "INTEGER", QMetaType.Type.Int),
            QgsVectorDataProvider.NativeType("Decimal", "DOUBLE", QMetaType.Type.Double),
            QgsVectorDataProvider.NativeType("Boolean", "BOOLEAN", QMetaType.Type.Bool),
            QgsVectorDataProvider.NativeType("Date", "DATE", QMetaType.Type.QDate),
            QgsVectorDataProvider.NativeType("Time", "TIME", QMetaType.Type.QTime),
            QgsVectorDataProvider.NativeType("Date & Time", "TIMESTAMP", QMetaType.Type.QDateTime),
        ])

        self._provider_options = providerOptions
        self._flags = flags
        self._is_valid = True
        # Apply a URI-persisted definition query after fields are available so
        # project reopen restores the filter (#138).
        if self._subset_expression_raw:
            self._apply_subset_expression(
                self._subset_expression_raw, update_feature_count=False
            )

    @classmethod
    def providerKey(cls) -> str:
        """Returns the memory provider key"""
        return "snowflakedb"

    @classmethod
    def description(cls) -> str:
        """Returns the memory provider description"""
        return "SnowflakeDB"

    @classmethod
    def createProvider(cls, uri, providerOptions, flags=QgsDataProvider.ReadFlags()):
        """Creates a VectorDataProvider of the appropriate type for the given column"""
        base_provider = SFVectorDataProvider(uri, providerOptions, flags)
        if base_provider._geo_column_type in ["NUMBER", "TEXT"]:
            return SFH3VectorDataProvider(uri, providerOptions, flags)
        elif base_provider._geo_column_type in ["GEOGRAPHY", "GEOMETRY"]:
            return SFGeoVectorDataProvider(uri, providerOptions, flags)
        else:
            return base_provider

    def _validate_primary_key(self) -> bool:
        """Return True only if the URI-supplied primary_key is actually unique.

        SNOW-3712083: the primary_key= URI component is persisted verbatim in
        .qgs/.qgz project files and is never re-checked on load, so a malicious
        project could point it at a non-unique column and turn a single-feature
        edit into a mass UPDATE/DELETE. We re-validate here (cheap declared-PK
        match first, duplicate-count fallback) and cache the result. Any failure
        fails closed (treated as not-unique / read-only).

        The declared-PK shortcut must bind to the *exact* catalog column
        identity: Snowflake distinguishes ``ID`` (unquoted) from ``"id"``
        (quoted), so the match is case-sensitive (identifiers_equal). A blanket
        ``.upper()`` fold would collapse those distinct identities and let a
        URI-supplied ``primary_key=ID`` skip the duplicate scan of a non-unique
        column that merely case-collides with the real key (SNOW-4134145 / CWE-178).
        """
        if self._primary_key_is_valid is not None:
            return self._primary_key_is_valid

        result = False
        try:
            if self._primary_key and self._table_name:
                declared = get_declared_primary_key(self._context_information)
                if declared and identifiers_equal(declared, self._primary_key):
                    result = True
                else:
                    result = not check_column_has_duplicates(
                        self._context_information, self._primary_key
                    )
        except Exception as e:
            QgsMessageLog.logMessage(
                f"Primary key validation failed; treating layer as read-only: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
            result = False

        self._primary_key_is_valid = result
        return result

    def capabilities(self) -> QgsVectorDataProvider.Capabilities:
        base_capabilities = (
            QgsVectorDataProvider.Capability.CreateSpatialIndex
            | QgsVectorDataProvider.Capability.SelectAtId
        )

        # An empty string used as a primary key signifies the absence of a defined primary key.
        if (
            self._primary_key == ""
            or self._geo_column_type not in ("GEOGRAPHY", "GEOMETRY")
            or (self._sql_query is not None and self._sql_query != "")
            or self._is_limited_unordered
            or getattr(self, "_extent_mode", False)
            or not self._validate_primary_key()
        ):
            reasons = []
            if self._primary_key == "":
                reasons.append("no primary key")
            if self._geo_column_type not in ("GEOGRAPHY", "GEOMETRY"):
                reasons.append(f"column type '{self._geo_column_type}' is not editable")
            if self._sql_query is not None and self._sql_query != "":
                reasons.append("custom SQL query layer")
            # SNOW-3712082: a randomly-sampled / unordered result set has no
            # stable feature ids, so edits could hit the wrong rows.
            if self._is_limited_unordered:
                reasons.append("row-capped/unordered result (unstable feature ids)")
            if getattr(self, "_extent_mode", False):
                reasons.append(
                    "map-extent loading (feature ids are per-query fetch order)"
                )
            # SNOW-3712083: refuse edits when the declared primary key cannot be
            # confirmed unique. Skip this reason for custom SQL query layers
            # (there is no base table to validate against, so it would only add
            # a misleading "primary key is not verified unique" to a layer whose
            # real blocker is already "custom SQL query layer").
            is_sql_query_layer = (
                self._sql_query is not None and self._sql_query != ""
            )
            if (
                self._primary_key != ""
                and not self._is_limited_unordered
                and not is_sql_query_layer
                and not self._validate_primary_key()
            ):
                reasons.append("primary key is not verified unique")
            # capabilities() is called often; log the reason once per provider.
            if not getattr(self, "_logged_readonly_reason", False):
                QgsMessageLog.logMessage(
                    f"Layer read-only: {', '.join(reasons)} "
                    f"(table={getattr(self, '_table_name', '?')})",
                    "Snowflake Plugin",
                    Qgis.MessageLevel.Info,
                )
                self._logged_readonly_reason = True
            return base_capabilities

        return (
            base_capabilities
            | QgsVectorDataProvider.Capability.AddFeatures
            | QgsVectorDataProvider.Capability.DeleteFeatures
            | QgsVectorDataProvider.Capability.ChangeAttributeValues
            | QgsVectorDataProvider.Capability.AddAttributes
            | QgsVectorDataProvider.Capability.DeleteAttributes
            | QgsVectorDataProvider.Capability.ChangeGeometries
        )

    def name(self) -> str:
        """Return the name of provider

        :return: Name of provider
        :rtype: str
        """
        return self.providerKey()

    def isValid(self) -> bool:
        return self._is_valid

    def connect_database(self):
        """Connects the database and loads the spatial extension"""
        self.connection_manager: SFConnectionManager = (
            SFConnectionManager.get_instance()
        )
        if self.connection_manager.get_connection(self._connection_name) is None:
            self.connection_manager.connect(
                self._connection_name, self._auth_information
            )

    def wkbType(self) -> QgsWkbTypes:
        """Detects the geometry type of the table, converts and return it to
        QgsWkbTypes.
        """
        if not self._column_geom:
            return QgsWkbTypes.Type.NoGeometry
        if not self._wkb_type:
            if not self._is_valid:
                self._wkb_type = QgsWkbTypes.Type.Unknown
            else:
                if self._geometry_type in mapping_snowflake_qgis_geometry:
                    geometry_type = mapping_snowflake_qgis_geometry[self._geometry_type]
                else:
                    self._wkb_type = QgsWkbTypes.Type.Unknown
                    return self._wkb_type

                self._wkb_type = geometry_type

        return self._wkb_type

    def updateExtents(self) -> None:
        """Update extent"""
        if self._extent is not None:
            self._extent.setNull()

    def get_geometry_column(self) -> str:
        """Returns the name of the geometry column"""
        return self._column_geom

    def primary_key(self) -> str:
        return self._primary_key

    def fields(self) -> QgsFields:
        """Detects field name and type. Converts the type into a QVariant, and returns a
        QgsFields containing QgsFields.
        If there is no sql subquery, all the fields are returned
        If there is a sql subquery, only the fields contained in the subquery are returned
        """
        if not self._fields:
            self._fields = QgsFields()
            if self._is_valid:
                if not self._sql_query:
                    # Filter by TABLE_CATALOG / TABLE_SCHEMA / TABLE_NAME so
                    # same-named tables in other DBs or schemas cannot bleed
                    # their columns into this layer's field list. DISTINCT is
                    # a belt-and-braces guard against any residual duplicates.
                    schema_filter = ""
                    if self._schema_name:
                        schema_filter = (
                            f" AND table_schema ILIKE"
                            f" {quote_literal(self._schema_name)}"
                        )
                    catalog_filter = ""
                    database_name = self._context_information.get("database_name")
                    if database_name:
                        catalog_filter = (
                            f" AND table_catalog ILIKE"
                            f" {quote_literal(database_name)}"
                        )
                    query = (
                        "SELECT DISTINCT column_name, data_type, numeric_scale, ordinal_position"  # nosec B608 - values escaped via quote_literal; catalog_filter/schema_filter built with quote_literal above
                        " FROM information_schema.columns "
                        f"WHERE table_name ILIKE {quote_literal(self._table_name)}"
                        f"{catalog_filter}"
                        f"{schema_filter}"
                        " AND data_type NOT IN ('GEOMETRY', 'GEOGRAPHY')"
                        " ORDER BY ordinal_position"
                    )

                    cur = self.connection_manager.execute_query(
                        connection_name=self._connection_name,
                        query=query,
                        context_information=self._context_information,
                        op_tag=build_op_tag(
                            "fields",
                            connection_name=self._connection_name,
                            schema=self._schema_name,
                            table=self._table_name,
                        ),
                    )

                    field_info = cur.fetchall()
                    cur.close()
                    for row in field_info:
                        field_name, field_type, numeric_scale = row[0], row[1], row[2]
                        qgs_field = create_qgs_field(
                            field_name,
                            map_numeric_type(field_type, numeric_scale),
                            type_name=field_type,
                        )
                        self._fields.append(qgs_field)
                else:
                    if not sql_statement_is_read_only(self._sql_query):
                        QgsMessageLog.logMessage(
                            "Custom SQL query layers must be read-only "
                            "SELECT-style statements.",
                            "Snowflake Plugin",
                            Qgis.MessageLevel.Critical,
                        )
                        return self._fields
                    field_info = []
                    cur = self.connection_manager.execute_query(
                        connection_name=self._connection_name,
                        query=self._sql_query,
                        context_information=self._context_information,
                        op_tag=build_op_tag(
                            "fields",
                            connection_name=self._connection_name,
                            schema=self._schema_name,
                            table=self._table_name,
                        ),
                    )
                    description = cur.description
                    cur.close()

                    for data in description:
                        # it is already used to set the feature id
                        if data[1] not in [14, 15]:
                            meta = SNOWFLAKE_METADATA_TYPE_CODE_DICT.get(
                                data[1],
                                SNOWFLAKE_METADATA_TYPE_CODE_DICT[2],
                            )
                            qvariant_type = meta.get("qvariant_type")
                            # description scale is at index 5; a FIXED (NUMBER)
                            # column with scale 0 is an integer, not a Double.
                            scale = data[5] if len(data) > 5 else None
                            if meta.get("name") == "FIXED" and str(scale) in (
                                "0",
                                "0.0",
                            ):
                                qvariant_type = QMetaType.Type.LongLong
                            qgs_field = create_qgs_field(
                                data[0],
                                qvariant_type,
                                type_name=meta.get("name", ""),
                            )
                            self._fields.append(qgs_field)

        return self._fields

    def defaultValue(self, fieldIndex, context=None):
        """Auto-generate the next sequential value for numeric primary key columns."""
        fields = self.fields()
        if fieldIndex < 0 or fieldIndex >= fields.count():
            return NULL
        field = fields.field(fieldIndex)
        if field.name() != self._primary_key:
            return NULL
        if field.type() not in (QMetaType.Type.Int, QMetaType.Type.Double, QMetaType.Type.LongLong):
            return NULL
        next_val = get_next_primary_key_value(
            self._context_information, self._table_name, self._primary_key,
        )
        if next_val is not None:
            # Wrap in QVariant for Qt6 consistency; some QGIS paths check
            # QVariant.isNull() and reject raw Python ints when a null-check
            # is expected.
            return QVariant(next_val)
        return NULL

    def defaultValueClause(self, fieldIndex):
        """Advertise an auto-increment default for the PK column.

        Returning a non-empty string tells QGIS' attribute form to treat the
        field as having a server-generated default, which triggers
        defaultValue() to populate the actual next ID on form open.
        """
        fields = self.fields()
        if fieldIndex < 0 or fieldIndex >= fields.count():
            return ""
        field = fields.field(fieldIndex)
        if field.name() != self._primary_key:
            return ""
        if field.type() not in (QMetaType.Type.Int, QMetaType.Type.Double, QMetaType.Type.LongLong):
            return ""
        return "Autogenerated"

    # URI keys used to find the boundary of the leading connection token.
    _URI_TOKEN_KEYS = (
        "connection_name", "authcfg", "sql_query", "sql", "schema_name",
        "table_name", "srid", "geom_column", "geometry_type",
        "geo_column_type", "primary_key", "load_all_rows",
        "single_geom_layer", "extent_mode", "filter",
    )

    @classmethod
    def _replace_connection_token(cls, uri: str, new_token: str) -> str:
        """Swap the leading connection_name=/authcfg= token for new_token."""
        pattern = r"(?:connection_name|authcfg)=.*?(?= (?:%s)=|$)" % "|".join(
            cls._URI_TOKEN_KEYS
        )
        stripped = re.sub(pattern, "", uri, count=1, flags=re.DOTALL).strip()
        return f"{new_token} {stripped}".strip()

    def dataSourceUri(self, expandAuthConfig=False):
        """Returns the data source specification.

        SNOW-3712094: the URI is serialised verbatim into .qgs/.qgz/.qlr files.
        When QGIS asks for the storable form (expandAuthConfig=False) we must
        never emit the raw connection alias, so we swap it for the redacted
        authcfg= token. Only when a caller explicitly requests the expanded
        form do we return the alias.

        :param bool expandAuthConfig: expand the auth config to the alias
        :returns: the data source uri
        """
        if expandAuthConfig:
            if "authcfg=" in self._uri and self._connection_name:
                return self._replace_connection_token(
                    self._uri, f"connection_name={self._connection_name}"
                )
            return self._uri

        if "authcfg=" in self._uri:
            return self._uri
        config_id = get_or_create_connection_authcfg(self._connection_name)
        if config_id:
            return self._replace_connection_token(self._uri, f"authcfg={config_id}")
        return self._uri

    def crs(self):
        return self._crs

    def featureSource(self):
        return SFFeatureSource(self)

    def storageType(self):
        return "Snowflake database"

    def is_view(self) -> bool:
        """
        Checks if the given table name corresponds to a view in the database.

        :return: True if the object is a view, False otherwise.
        :rtype: bool
        """
        if self._sql_query:
            return False

        query = (
            "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
        )
        cur = self.connection_manager.execute_query(
            connection_name=self._connection_name,
            query=query,
            context_information=self._context_information,
            op_tag=build_op_tag(
                "is_view",
                connection_name=self._connection_name,
                schema=self._schema_name,
                table=self._table_name,
            ),
        )
        view_list = [elem[0] for elem in cur.fetchall()]
        cur.close()

        return self._table_name in view_list

    def uniqueValues(self, fieldIndex: int, limit: int = -1) -> set:
        """Returns the unique values of a field

        :param fieldIndex: Index of field
        :type fieldIndex: int
        :param limit: limit of returned values
        :type limit: int
        """
        column_name = self.fields().field(fieldIndex).name()
        results = set()
        quoted_col = quote_identifier(column_name)
        query = f"SELECT DISTINCT {quoted_col} FROM {self._from_clause}"  # nosec B608 - identifier escaped via quote_identifier; from_clause is pre-quoted
        where_parts = self._aggregate_where_parts()
        if where_parts:
            query += " WHERE " + " AND ".join(f"({part})" for part in where_parts)  # nosec B608 - parts are compiler-validated / built from quoted identifiers
        query += f" ORDER BY {quoted_col}"
        if limit >= 0:
            query += f" LIMIT {limit}"  # nosec B608 - limit is an int

        cur = self.connection_manager.execute_query(
            connection_name=self._connection_name,
            query=query,
            context_information=self._context_information,
            op_tag=build_op_tag(
                "unique_values",
                connection_name=self._connection_name,
                schema=self._schema_name,
                table=self._table_name,
            ),
        )

        for elem in cur.fetchall():
            results.add(elem[0])
        cur.close()

        return results

    # Field types whose MIN/MAX Snowflake can compute and QGIS can consume.
    _MINMAX_FIELD_TYPES = (
        QMetaType.Type.Int,
        QMetaType.Type.LongLong,
        QMetaType.Type.Double,
        QMetaType.Type.QString,
        QMetaType.Type.QDate,
        QMetaType.Type.QTime,
        QMetaType.Type.QDateTime,
    )
    _MINMAX_UNSUPPORTED_TYPE_NAMES = (
        "VARIANT", "OBJECT", "ARRAY", "BINARY", "GEOGRAPHY", "GEOMETRY",
    )

    def _aggregate_where_parts(self) -> list:
        """Row filters MIN/MAX must share with the layer's feature fetch."""
        compiled_subset = self.compiledSubsetString()
        return [compiled_subset] if compiled_subset else []

    @staticmethod
    def _aggregate_to_qt(value, field_type):
        """Convert a MIN/MAX result with the same rules as the feature iterator
        (Decimal -> float, date/time values -> Qt types)."""
        if value is None:
            return None
        if field_type == QMetaType.Type.QDate:
            return QDate(value)
        if field_type == QMetaType.Type.QTime:
            return QTime(value)
        if field_type == QMetaType.Type.QDateTime:
            return QDateTime(value)
        if field_type == QMetaType.Type.Double:
            return float(value)
        if field_type in (QMetaType.Type.Int, QMetaType.Type.LongLong):
            return int(value) if value == int(value) else float(value)
        return value

    def _aggregate_value(self, index: int, function: str, fallback):
        """MIN/MAX of one column computed in Snowflake (cached until
        reloadData()); ``fallback`` is the default full-scan implementation,
        used for columns Snowflake cannot aggregate."""
        fields = self.fields()
        if index < 0 or index >= fields.count():
            return fallback(index)
        field = fields.field(index)
        if (
            not self._is_valid
            or field.type() not in self._MINMAX_FIELD_TYPES
            or field.typeName().upper() in self._MINMAX_UNSUPPORTED_TYPE_NAMES
        ):
            return fallback(index)
        cache_key = (index, function)
        if cache_key in self._minmax_cache:
            return self._minmax_cache[cache_key]

        query = (
            f"SELECT {function}({quote_identifier(field.name())}) "  # nosec B608 - function is a fixed MIN/MAX literal; identifier escaped; from_clause pre-quoted
            f"FROM {self._from_clause}"
        )
        where_parts = self._aggregate_where_parts()
        if where_parts:
            query += " WHERE " + " AND ".join(f"({part})" for part in where_parts)  # nosec B608 - parts are compiler-validated / built from quoted identifiers

        cur = None
        try:
            cur = self.connection_manager.execute_query(
                connection_name=self._connection_name,
                query=query,
                context_information=self._context_information,
                op_tag=build_op_tag(
                    function.lower(),
                    connection_name=self._connection_name,
                    schema=self._schema_name,
                    table=self._table_name,
                ),
            )
            row = cur.fetchone()
            result = self._aggregate_to_qt(
                row[0] if row else None, field.type()
            )
        except Exception as e:
            QgsMessageLog.logMessage(
                f"{function} pushdown failed, scanning features instead: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
            return fallback(index)
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:  # nosec B110 - best-effort cursor close
                    pass
        self._minmax_cache[cache_key] = result
        return result

    def minimumValue(self, index: int):
        return self._aggregate_value(index, "MIN", super().minimumValue)

    def maximumValue(self, index: int):
        return self._aggregate_value(index, "MAX", super().maximumValue)

    def getFeatures(self, request=QgsFeatureRequest()) -> QgsFeature:
        """Return next feature"""
        return QgsFeatureIterator(SFFeatureIterator(SFFeatureSource(self), request))

    def subsetString(self) -> str:
        """Return the user-facing definition query (QGIS expression).

        The compiled Snowflake predicate used in SQL lives in
        ``filter_where_clause``. QGIS persists filters via ``dataSourceUri()``,
        which embeds the expression as a percent-encoded ``filter=`` token.
        """
        return self._subset_expression_raw or ""

    def compiledSubsetString(self) -> typing.Optional[str]:
        """Return the compiler-validated Snowflake WHERE predicate, if any."""
        return self.filter_where_clause

    def _apply_subset_expression(
        self, subsetstring: str, update_feature_count: bool = True
    ) -> bool:
        """Compile ``subsetstring`` and sync URI / in-memory filter state."""
        if subsetstring:
            # Project files and Query Builder text are attacker-influenceable,
            # so only a fully-compiled, quoted predicate is kept for SQL.
            compiled = compile_expression_to_sql(subsetstring, self.fields())
            if not compiled:
                QgsMessageLog.logMessage(
                    "Subset string could not be safely compiled to SQL; "
                    "rejecting it.",
                    "Snowflake Plugin",
                    Qgis.MessageLevel.Warning,
                )
                self._subset_expression_raw = None
                self.filter_where_clause = None
                self._uri = set_uri_filter(self._uri, None)
                return False
            self._subset_expression_raw = subsetstring
            self.filter_where_clause = compiled
            self._uri = set_uri_filter(self._uri, subsetstring)
        else:
            self._subset_expression_raw = None
            self.filter_where_clause = None
            self._uri = set_uri_filter(self._uri, None)

        if update_feature_count:
            self._feature_count = None
            self.reloadData()

        return True

    def setSubsetString(
        self, subsetstring: str, updateFeatureCount: bool = True
    ) -> bool:
        return self._apply_subset_expression(
            subsetstring or "", update_feature_count=updateFeatureCount
        )

    def supportsSubsetString(self) -> bool:
        return True

    def get_field_index_by_type(self, field_type: QMetaType) -> list:
        """This method identifies the field index for the type passed as an argument.

        :return: List of column indexes for type requested
        :rtype: list
        """
        fields_index = []

        for i in range(self._fields.count()):
            field = self._fields[i]
            if field.type() == field_type:
                fields_index.append(i)

        return fields_index

    def reloadData(self):
        """Reload data from the data source."""
        self._features = []
        self._features_loaded = False
        self._feature_count = None
        self._extent = None
        self._extent_cache_key = None
        self._extent_cache_features = []
        self._minmax_cache = {}
        self.connect_database()
        # Notify QGIS so the layer-level feature cache (QgsVectorLayerCache)
        # and the attribute table model refresh without requiring the user
        # to close and reopen the layer.
        self.dataChanged.emit()

    # -- QGIS QMetaType -> Snowflake DDL type mapping for addAttributes ------
    _QGIS_TO_SF_TYPE = {
        QMetaType.Type.QString: "TEXT",
        QMetaType.Type.Int: "INTEGER",
        QMetaType.Type.LongLong: "NUMBER",
        QMetaType.Type.Double: "DOUBLE",
        QMetaType.Type.QDate: "DATE",
        QMetaType.Type.QTime: "TIME",
        QMetaType.Type.QDateTime: "TIMESTAMP",
        QMetaType.Type.Bool: "BOOLEAN",
    }

    def _ensure_features_loaded(self) -> None:
        """Populate the fid-indexed feature cache if it is empty.

        The edit methods map a QGIS feature id to its row via self._features,
        which reloadData() clears after every commit. In the normal UI flow
        QGIS re-reads features (repopulating the cache) before the next edit,
        but consecutive programmatic edits can index an empty cache and crash.
        A full getFeatures() pass rebuilds the cache with the same 0-based fids.
        """
        if not self._features:
            for _ in self.getFeatures():
                pass

    def changeGeometryValues(self, geometry_map: typing.Any) -> bool:
        if isinstance(geometry_map, dict) and geometry_map:
            self._ensure_features_loaded()
            all_ok = True
            rows = []
            for f_key, geometry in geometry_map.items():
                geometry: QgsGeometry
                if f_key < 0 or f_key >= len(self._features):
                    all_ok = False
                    continue
                feature: QgsFeature = self._features[f_key]
                rows.append(
                    (geometry.asWkt(), feature.attribute(self.primary_key()))
                )
            if rows:
                context = copy.deepcopy(self._context_information)
                context["column_geom"] = self._column_geom
                context["primary_key_name"] = self.primary_key()
                context["table_name"] = self._table_name
                if not update_table_geometries(
                    context, rows, self._geo_column_type, self._srid
                ):
                    all_ok = False
            self.reloadData()
            return all_ok
        return False

    @staticmethod
    def _unwrap_value(val):
        """Convert QVariant / NULL sentinel / Qt date types to plain Python
        values the Snowflake connector can bind."""
        if isinstance(val, QVariant):
            val = None if val.isNull() else val.value()
        if isinstance(val, QDateTime):
            return val.toPyDateTime() if val.isValid() else None
        if isinstance(val, QDate):
            return val.toPyDate() if val.isValid() else None
        if isinstance(val, QTime):
            return val.toPyTime() if val.isValid() else None
        return val

    def changeAttributeValues(self, attr_map: typing.Dict[int, typing.Dict[int, typing.Any]]) -> bool:
        if not isinstance(attr_map, dict) or not attr_map:
            return False
        try:
            self._ensure_features_loaded()
            all_ok = True
            fields = self.fields()
            pk_name = self.primary_key()
            # Features that edit the same set of columns share one UPDATE.
            groups: typing.Dict[tuple, list] = {}
            for fid, field_map in attr_map.items():
                if fid < 0 or fid >= len(self._features):
                    all_ok = False
                    continue
                feature: QgsFeature = self._features[fid]
                field_indexes = tuple(sorted(field_map))
                pk_value = self._unwrap_value(feature.attribute(pk_name))
                groups.setdefault(field_indexes, []).append(
                    (pk_value,)
                    + tuple(
                        self._unwrap_value(field_map[idx]) for idx in field_indexes
                    )
                )
            for field_indexes, rows in groups.items():
                context = copy.deepcopy(self._context_information)
                context["primary_key_name"] = pk_name
                context["table_name"] = self._table_name
                err = update_table_attributes(
                    context,
                    [fields.field(idx).name() for idx in field_indexes],
                    rows,
                )
                if err:
                    self.pushError(err)
                    all_ok = False
            if all_ok:
                self.reloadData()
            return all_ok
        except Exception as e:
            self.pushError(f"changeAttributeValues: {e}")
            return False

    def addFeatures(self, flist: typing.List[QgsFeature], flags=None) -> typing.Tuple[bool, typing.List[QgsFeature]]:
        if not flist:
            return False, []
        try:
            fields = self.fields()
            col_names = [self._column_geom] + [
                fields.field(i).name() for i in range(fields.count())
            ]
            rows = [
                (feat.geometry().asWkt() if feat.hasGeometry() else None,)
                + tuple(
                    self._unwrap_value(feat.attribute(i))
                    for i in range(fields.count())
                )
                for feat in flist
            ]
            context = copy.deepcopy(self._context_information)
            context["table_name"] = self._table_name
            err = insert_table_features(context, col_names, rows)
            all_ok = not err
            if err:
                self.pushError(err)
            self.reloadData()
            if not err:
                self._stamp_inserted_feature_ids(flist)
            return all_ok, flist
        except Exception as e:
            self.pushError(f"addFeatures: {e}")
            return False, []

    def _stamp_inserted_feature_ids(self, flist: typing.List[QgsFeature]) -> None:
        """Give inserted features the same fid the reloaded cache assigns them.

        Feature ids are positions in the fid-indexed cache (self._features), the
        same numbering every edit method uses. Stamping the primary key value
        instead would alias an unrelated row whenever pk != position.
        """
        pk_name = self._primary_key
        if not pk_name:
            return
        try:
            self._ensure_features_loaded()
            fid_by_pk = {}
            for cached in self._features:
                fid_by_pk.setdefault(
                    self._unwrap_value(cached.attribute(pk_name)), cached.id()
                )
            for feat in flist:
                pk_val = self._unwrap_value(feat.attribute(pk_name))
                if pk_val is not None and pk_val in fid_by_pk:
                    feat.setId(fid_by_pk[pk_val])
        except Exception as e:
            QgsMessageLog.logMessage(
                f"Could not map inserted features to feature ids: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )

    def deleteFeatures(self, fids: typing.List[int]) -> bool:
        if not fids:
            return False
        try:
            self._ensure_features_loaded()
            pk_values = []
            for fid in fids:
                if fid < 0 or fid >= len(self._features):
                    self.pushError(
                        f"deleteFeatures: feature id {fid} is not in the current "
                        "feature cache; skipping."
                    )
                    continue
                feature: QgsFeature = self._features[fid]
                pk_values.append(self._unwrap_value(feature.attribute(self.primary_key())))
            if not pk_values:
                return False
            context = copy.deepcopy(self._context_information)
            context["primary_key_name"] = self.primary_key()
            context["table_name"] = self._table_name
            err = delete_table_features(context, pk_values)
            self.reloadData()
            if err:
                self.pushError(err)
                return False
            return True
        except Exception as e:
            self.pushError(f"deleteFeatures: {e}")
            return False

    def addAttributes(self, attrs: typing.List[QgsField]) -> bool:
        if not attrs:
            return False
        columns = []
        for field in attrs:
            sf_type = self._QGIS_TO_SF_TYPE.get(field.type(), "TEXT")
            columns.append((field.name(), sf_type))
        context = copy.deepcopy(self._context_information)
        context["table_name"] = self._table_name
        err = alter_table_add_columns(context, columns)
        if err:
            self.pushError(err)
            return False
        if self._fields:
            for field in attrs:
                self._fields.append(QgsField(field))
        for feat in self._features:
            cur_attrs = feat.attributes()
            cur_attrs.extend([None] * len(columns))
            feat.setAttributes(cur_attrs)
        return True

    def deleteAttributes(self, attrs: typing.List[int]) -> bool:
        if not attrs:
            return False
        fields = self.fields()
        col_names = [fields.field(idx).name() for idx in attrs]
        context = copy.deepcopy(self._context_information)
        context["table_name"] = self._table_name
        err = alter_table_drop_columns(context, col_names)
        if err:
            self.pushError(err)
            return False
        if self._fields:
            new_fields = QgsFields()
            for i in range(self._fields.count()):
                if i not in attrs:
                    new_fields.append(self._fields.field(i))
            self._fields = new_fields
        indices_to_drop = sorted(attrs, reverse=True)
        for feat in self._features:
            cur_attrs = feat.attributes()
            for idx in indices_to_drop:
                if idx < len(cur_attrs):
                    del cur_attrs[idx]
            feat.setAttributes(cur_attrs)
        return True

    def extent(self) -> QgsRectangle:
        """Attribute-only layers have no spatial extent (#105)."""
        if self._extent is None:
            self._extent = QgsRectangle()
        return self._extent

    @staticmethod
    def _rectangle_from_bounds(extent_bounds) -> QgsRectangle:
        """Build a QgsRectangle from a Snowflake MIN/MAX row.

        Empty layers (or geometry-type filters that match nothing) return
        ``(None, None, None, None)`` from MIN/MAX. Unpacking those into
        ``QgsRectangle(*)`` raises TypeError on PyQGIS.
        """
        if (
            not extent_bounds
            or len(extent_bounds) < 4
            or any(v is None for v in extent_bounds[:4])
        ):
            return QgsRectangle()
        return QgsRectangle(
            float(extent_bounds[0]),
            float(extent_bounds[1]),
            float(extent_bounds[2]),
            float(extent_bounds[3]),
        )

    def featureCount(self) -> int:
        """Row count for attribute-only (no geometry) table layers (#105)."""
        if self._feature_count is not None:
            return self._feature_count
        if not self._is_valid or not self._table_name:
            self._feature_count = 0
            return self._feature_count
        if self._is_limited_unordered:
            self._feature_count = limit_size_for_type(self._geo_column_type or "")
            return self._feature_count

        cheap = get_cheap_row_count(self._context_information)
        if cheap is not None and not self.compiledSubsetString():
            self._feature_count = cheap
            return self._feature_count

        where_clause = ""
        compiled_subset = self.compiledSubsetString()
        if compiled_subset:
            where_clause = f" WHERE {compiled_subset}"  # nosec B608 - compiledSubsetString is compiler-validated
        query = f"SELECT COUNT(*) FROM {self._from_clause}{where_clause}"  # nosec B608 - from_clause pre-quoted
        cur = self.connection_manager.execute_query(
            connection_name=self._connection_name,
            query=query,
            context_information=self._context_information,
            op_tag=build_op_tag(
                "featurecount",
                connection_name=self._connection_name,
                schema=self._schema_name,
                table=self._table_name,
            ),
        )
        self._feature_count = cur.fetchone()[0]
        cur.close()
        return self._feature_count


class SFGeoVectorDataProvider(SFVectorDataProvider):
    """The VectorDataProvider for GEOGRAPHY and GEOMETRY columns"""

    def __init__(
        self,
        uri="",
        providerOptions=QgsDataProvider.ProviderOptions(),
        flags=QgsDataProvider.ReadFlags(),
    ):
        super().__init__(uri, providerOptions, flags)
        if self._is_valid:
            self._discover_geometry_type_if_blank()

    def _discover_geometry_type_if_blank(self) -> None:
        """Fill blank geometry_type from one sample GeoJSON type for WKB/CRS UI."""
        if not self._column_geom:
            return
        if (self._geometry_type or "").strip():
            return
        if self._geo_column_type not in ("GEOGRAPHY", "GEOMETRY"):
            return
        qgeom = quote_identifier(self._column_geom)
        query = (
            f"SELECT ST_ASGEOJSON({qgeom}):type::string "  # nosec B608 - identifier escaped; from_clause pre-quoted
            f"FROM {self._from_clause} "
            f"WHERE {qgeom} IS NOT NULL LIMIT 1"
        )
        cur = None
        try:
            cur = self.connection_manager.execute_query(
                connection_name=self._connection_name,
                query=query,
                context_information=self._context_information,
                op_tag=build_op_tag(
                    "discover_geom_type",
                    connection_name=self._connection_name,
                    schema=self._schema_name,
                    table=self._table_name,
                ),
            )
            row = cur.fetchone() if cur is not None else None
            if not row or not row[0]:
                return
            geo_type = str(row[0]).strip()
            if geo_type in mapping_snowflake_qgis_geometry:
                self._geometry_type = geo_type
                self._wkb_type = None
        except Exception as e:
            QgsMessageLog.logMessage(
                f"Could not discover geometry_type: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:  # nosec B110 - best-effort cursor close in finally
                    pass

    def _geometry_type_filter(self) -> str:
        """Return the geometry-type predicate the feature iterator uses so
        COUNT/extent match the rows the layer actually shows.

        A GEOGRAPHY/GEOMETRY column can mix geometry families; the plugin
        splits those into one layer per type, so featureCount()/extent() must
        restrict to this layer's type (plus its single/multi partner) instead
        of counting the whole table. Blank geometry_type (incomplete URI) uses
        a NULL check so we never emit ``IN ('')``.
        """
        qgeom = quote_identifier(self._column_geom)
        if not (self._geometry_type or "").strip():
            return f"{qgeom} IS NOT NULL"
        dimension = mapping_geometry_type_to_dimension.get(self._geometry_type)
        if dimension is not None:
            # Cheap per-row check (no GeoJSON parse). GeometryCollections of
            # the same dimension also pass; the feature iterator drops them.
            return f"ST_DIMENSION({qgeom}) = {dimension}"  # nosec B608 - identifier escaped via quote_identifier; dimension is an int from a fixed mapping
        types = [self._geometry_type]
        mapped = mapping_multi_single_to_geometry_type.get(self._geometry_type)
        if mapped:
            types.append(mapped)
        in_list = ", ".join(quote_literal(t) for t in types)
        return f"ST_ASGEOJSON({qgeom}):type::string IN ({in_list})"  # nosec B608 - identifier escaped via quote_identifier; types escaped via quote_literal

    def _aggregate_where_parts(self) -> list:
        """Restrict MIN/MAX to the rows this layer shows (its geometry type)."""
        parts = []
        if self._column_geom:
            if getattr(self, "_single_geom_layer", False) or not (
                self._geometry_type or ""
            ).strip():
                parts.append(f"{quote_identifier(self._column_geom)} IS NOT NULL")
            else:
                parts.append(self._geometry_type_filter())
        return parts + super()._aggregate_where_parts()

    def featureCount(self) -> int:
        """returns the number of entities in the table"""

        if self._feature_count is None:
            if not self._is_valid:
                self._feature_count = 0
            else:
                if self._is_limited_unordered:
                    self._feature_count = limit_size_for_type(self._geo_column_type)
                elif getattr(self, "_extent_mode", False):
                    # Avoid a full-table COUNT(*) on every extent-mode layer.
                    cheap = get_cheap_row_count(self._context_information)
                    self._feature_count = cheap if cheap is not None else -1
                else:
                    # The feature iterator always restricts rows to this layer's
                    # geometry type (which also drops NULL geometries), so COUNT
                    # must match. For a single-geometry-family layer every
                    # non-null row is that one type, so a cheap "geom IS NOT
                    # NULL" is an exact equivalent that avoids the per-row
                    # ST_DIMENSION check the type predicate would cost.
                    where_parts = []
                    if getattr(self, "_single_geom_layer", False) or not (
                        self._geometry_type or ""
                    ).strip():
                        where_parts.append(
                            f"{quote_identifier(self._column_geom)} IS NOT NULL"  # nosec B608 - identifier escaped via quote_identifier
                        )
                    else:
                        where_parts.append(self._geometry_type_filter())
                    compiled_subset = self.compiledSubsetString()
                    if compiled_subset:
                        where_parts.append(compiled_subset)  # nosec B608 - compiledSubsetString is compiler-validated & quoted in setSubsetString
                    query = f"SELECT COUNT(*) FROM {self._from_clause}"  # nosec B608 - from_clause pre-quoted; geometry-type filter escaped in _geometry_type_filter
                    if where_parts:
                        query += " WHERE " + " AND ".join(where_parts)

                    cur = self.connection_manager.execute_query(
                        connection_name=self._connection_name,
                        query=query,
                        context_information=self._context_information,
                        op_tag=build_op_tag(
                            "featurecount",
                            connection_name=self._connection_name,
                            schema=self._schema_name,
                            table=self._table_name,
                        ),
                    )

                    self._feature_count = cur.fetchone()[0]
                    cur.close()

        return self._feature_count

    def extent(self) -> QgsRectangle:
        """Calculates the extent of the bend and returns a QgsRectangle"""
        if self._extent is None:
            if not self._is_valid or not self._column_geom:
                self._extent = QgsRectangle()
            else:
                qgeom = quote_identifier(self._column_geom)
                where_clause = f"{qgeom} IS NOT NULL"
                if not getattr(self, "_single_geom_layer", False) and (
                    self._geometry_type or ""
                ).strip():
                    where_clause += f" AND {self._geometry_type_filter()}"
                query = (
                    f'SELECT MIN(ST_XMIN({qgeom})), '  # nosec B608 - identifier escaped via quote_identifier; from_clause pre-quoted; geometry-type filter escaped in _geometry_type_filter
                    f'MIN(ST_YMIN({qgeom})), '
                    f'MAX(ST_XMAX({qgeom})), '
                    f'MAX(ST_YMAX({qgeom})) '
                    f"FROM {self._from_clause} "
                    f"WHERE {where_clause}"
                )

                cur = self.connection_manager.execute_query(
                    connection_name=self._connection_name,
                    query=query,
                    context_information=self._context_information,
                    op_tag=build_op_tag(
                        "extent",
                        connection_name=self._connection_name,
                        schema=self._schema_name,
                        table=self._table_name,
                    ),
                )

                extent_bounds = cur.fetchone()
                cur.close()

                self._extent = self._rectangle_from_bounds(extent_bounds)

        return self._extent


class SFH3VectorDataProvider(SFVectorDataProvider):
    """The VectorDataProvider for H3 columns"""

    def __init__(
        self,
        uri="",
        providerOptions=QgsDataProvider.ProviderOptions(),
        flags=QgsDataProvider.ReadFlags(),
    ):
        super().__init__(uri, providerOptions, flags)
        self._h3_trusted = False
        self._h3_resolution = None
        qgeom = quote_identifier(self._column_geom)
        query = f'SELECT H3_IS_VALID_CELL({qgeom}) FROM {self._from_clause} WHERE {qgeom} IS NOT NULL LIMIT 1'  # nosec B608 - identifier escaped via quote_identifier; from_clause pre-quoted

        cur = self.connection_manager.execute_query(
            connection_name=self._connection_name,
            query=query,
            context_information=self._context_information,
            op_tag=build_op_tag(
                "h3_validate",
                connection_name=self._connection_name,
                schema=self._schema_name,
                table=self._table_name,
            ),
        )

        # Empty tables (or all-NULL H3 columns) return no row; treat as invalid
        # instead of crashing on fetchone()[0].
        row = cur.fetchone() if cur is not None else None
        self._is_valid = bool(row[0]) if row else False
        if cur is not None:
            try:
                cur.close()
            except Exception:  # nosec B110 - best-effort cursor close after H3 probe
                pass

        # Once the column validates, trust subsequent fetches to skip the
        # per-row H3_IS_VALID_CELL gate and cache resolution for coverage filters.
        if self._is_valid:
            self._h3_trusted = True
            res_query = (
                f"SELECT H3_GET_RESOLUTION({qgeom}) FROM {self._from_clause} "  # nosec B608 - identifier escaped; from_clause pre-quoted
                f"WHERE {qgeom} IS NOT NULL LIMIT 1"
            )
            res_cur = None
            try:
                res_cur = self.connection_manager.execute_query(
                    connection_name=self._connection_name,
                    query=res_query,
                    context_information=self._context_information,
                    op_tag=build_op_tag(
                        "h3_resolution",
                        connection_name=self._connection_name,
                        schema=self._schema_name,
                        table=self._table_name,
                    ),
                )
                res_row = res_cur.fetchone() if res_cur is not None else None
                if res_row and res_row[0] is not None:
                    self._h3_resolution = int(res_row[0])
            except Exception as e:
                QgsMessageLog.logMessage(
                    f"Could not resolve H3 resolution for coverage filters: {e}",
                    "Snowflake Plugin",
                    Qgis.MessageLevel.Info,
                )
            finally:
                if res_cur is not None:
                    try:
                        res_cur.close()
                    except Exception:  # nosec B110 - best-effort cursor close
                        pass

    def _h3_where_clause(self) -> str:
        """Non-null (trusted) or H3_IS_VALID_CELL predicate for H3 columns."""
        qgeom = quote_identifier(self._column_geom)
        if getattr(self, "_h3_trusted", False):
            return f"{qgeom} IS NOT NULL"
        return f"H3_IS_VALID_CELL({qgeom})"

    def _aggregate_where_parts(self) -> list:
        """Restrict MIN/MAX to valid H3 cells, as the feature fetch does."""
        return [self._h3_where_clause()] + super()._aggregate_where_parts()

    def featureCount(self) -> int:
        """returns the number of entities in the table"""
        if self._feature_count is None:
            if not self._is_valid:
                self._feature_count = 0
            else:
                if self._is_limited_unordered:
                    self._feature_count = limit_size_for_type(self._geo_column_type)
                    return self._feature_count
                if getattr(self, "_extent_mode", False):
                    cheap = get_cheap_row_count(self._context_information)
                    self._feature_count = cheap if cheap is not None else -1
                    return self._feature_count

                query = f"SELECT COUNT(*) FROM {self._from_clause}"  # nosec B608 - from_clause pre-quoted
                query += f" WHERE {self._h3_where_clause()}"  # nosec B608 - identifier escaped in _h3_where_clause
                compiled_subset = self.compiledSubsetString()
                if compiled_subset:
                    query += f" AND {compiled_subset}"  # nosec B608 - compiledSubsetString is compiler-validated & quoted in setSubsetString

                cur = self.connection_manager.execute_query(
                    connection_name=self._connection_name,
                    query=query,
                    context_information=self._context_information,
                    op_tag=build_op_tag(
                        "featurecount",
                        connection_name=self._connection_name,
                        schema=self._schema_name,
                        table=self._table_name,
                    ),
                )

                self._feature_count = cur.fetchone()[0]
                cur.close()

        return self._feature_count

    def extent(self) -> QgsRectangle:
        """Calculates the extent from H3 cell centroids (cheaper than boundaries)."""
        if self._extent is None:
            if not self._is_valid or not self._column_geom:
                self._extent = QgsRectangle()
            else:
                qgeom = quote_identifier(self._column_geom)
                # H3_CELL_TO_POINT avoids building full boundary polygons four times.
                query = (
                    f"SELECT MIN(ST_X(H3_CELL_TO_POINT({qgeom}))), "  # nosec B608 - identifier escaped; from_clause pre-quoted
                    f"MIN(ST_Y(H3_CELL_TO_POINT({qgeom}))), "
                    f"MAX(ST_X(H3_CELL_TO_POINT({qgeom}))), "
                    f"MAX(ST_Y(H3_CELL_TO_POINT({qgeom}))) "
                    f"FROM {self._from_clause} "
                    f"WHERE {self._h3_where_clause()}"
                )

                cur = self.connection_manager.execute_query(
                    connection_name=self._connection_name,
                    query=query,
                    context_information=self._context_information,
                    op_tag=build_op_tag(
                        "extent",
                        connection_name=self._connection_name,
                        schema=self._schema_name,
                        table=self._table_name,
                    ),
                )

                extent_bounds = cur.fetchone()
                cur.close()

                self._extent = self._rectangle_from_bounds(extent_bounds)

        return self._extent
