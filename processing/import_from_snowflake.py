"""Import from Snowflake -- download a Snowflake table to a local vector layer."""

import datetime
import os
from decimal import Decimal

from qgis.core import (
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterString,
    QgsProcessingParameterNumber,
    QgsProcessingParameterFeatureSink,
    QgsFields,
    QgsField,
    QgsFeature,
    QgsGeometry,
    QgsGeometryCollection,
    QgsWkbTypes,
    QgsCoordinateReferenceSystem,
)
from qgis.PyQt.QtCore import QCoreApplication, QDate, QDateTime, QMetaType, QTime
from qgis.PyQt.QtGui import QIcon

_IMAGES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "images")


_GEO_TYPE_TO_WKB = {
    "Point": QgsWkbTypes.Type.Point,
    "MultiPoint": QgsWkbTypes.Type.MultiPoint,
    "LineString": QgsWkbTypes.Type.LineString,
    "MultiLineString": QgsWkbTypes.Type.MultiLineString,
    "Polygon": QgsWkbTypes.Type.Polygon,
    "MultiPolygon": QgsWkbTypes.Type.MultiPolygon,
    "GeometryCollection": QgsWkbTypes.Type.GeometryCollection,
}


def _pick_wkb_type(geo_types):
    """Choose a WKB type that can hold all detected source geometry types."""
    if not geo_types:
        return QgsWkbTypes.Type.Unknown
    unique = list(dict.fromkeys(geo_types))
    if len(unique) == 1:
        return _GEO_TYPE_TO_WKB.get(unique[0], QgsWkbTypes.Type.Unknown)
    categories = set()
    for t in unique:
        if "Point" in t:
            categories.add("point")
        elif "LineString" in t:
            categories.add("line")
        elif "Polygon" in t:
            categories.add("polygon")
        else:
            categories.add("other")
    if categories == {"point"}:
        return QgsWkbTypes.Type.MultiPoint
    if categories == {"line"}:
        return QgsWkbTypes.Type.MultiLineString
    if categories == {"polygon"}:
        return QgsWkbTypes.Type.MultiPolygon
    # Memory sinks reject Unknown, and a GeometryCollection sink rejects plain
    # Point/Polygon features, so the write loop wraps each geometry in a
    # one-part collection (see _wrap_in_collection).
    return QgsWkbTypes.Type.GeometryCollection


def _wrap_in_collection(geom):
    """Wrap a geometry in a one-part GeometryCollection (no-op if already one)."""
    if geom.isNull() or QgsWkbTypes.flatType(geom.wkbType()) == QgsWkbTypes.Type.GeometryCollection:
        return geom
    collection = QgsGeometryCollection()
    collection.addGeometry(geom.constGet().clone())
    return QgsGeometry(collection)


class ImportFromSnowflakeAlgorithm(QgsProcessingAlgorithm):

    CONNECTION = "CONNECTION"
    SCHEMA = "SCHEMA"
    TABLE = "TABLE"
    GEO_COLUMN = "GEO_COLUMN"
    WHERE_CLAUSE = "WHERE_CLAUSE"
    LIMIT = "LIMIT"
    OUTPUT_TABLE = "OUTPUT_TABLE"
    OUTPUT = "OUTPUT"

    def name(self):
        return "importfromsnowflake"

    def displayName(self):
        return self.tr("Import from Snowflake")

    def group(self):
        return self.tr("Database")

    def groupId(self):
        return "database"

    def shortHelpString(self):
        return self.tr(
            "Downloads features from a Snowflake table into a local vector layer. "
            "Supports optional WHERE filtering and row limit. "
            "When Output table name is set, writes a CREATE TABLE AS SELECT "
            "result in Snowflake instead of downloading rows."
        )

    def icon(self):
        return QIcon(os.path.join(_IMAGES_DIR, "qgis_logo.svg"))

    def tr(self, string):
        return QCoreApplication.translate("Processing", string)

    def createInstance(self):
        return ImportFromSnowflakeAlgorithm()

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterString(
            self.CONNECTION, self.tr("Connection name"),
        ))
        self.addParameter(QgsProcessingParameterString(
            self.SCHEMA, self.tr("Schema name"), defaultValue="PUBLIC",
        ))
        self.addParameter(QgsProcessingParameterString(
            self.TABLE, self.tr("Table name"),
        ))
        self.addParameter(QgsProcessingParameterString(
            self.GEO_COLUMN, self.tr("Geometry column name"), defaultValue="GEO",
        ))
        self.addParameter(QgsProcessingParameterString(
            self.WHERE_CLAUSE, self.tr("WHERE clause (optional)"),
            optional=True, defaultValue="",
        ))
        self.addParameter(QgsProcessingParameterNumber(
            self.LIMIT, self.tr("Row limit (0 = no limit)"),
            type=QgsProcessingParameterNumber.Type.Integer,
            defaultValue=50000, minValue=0,
        ))
        self.addParameter(QgsProcessingParameterString(
            self.OUTPUT_TABLE,
            self.tr(
                "Output table name (optional; CREATE TABLE AS SELECT in "
                "Snowflake instead of downloading)"
            ),
            optional=True,
            defaultValue="",
        ))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.OUTPUT, self.tr("Output layer"),
        ))

    def _extra_where(self, parameters, context, feedback, geo_column_type, srid):
        """Optional spatial (or other) WHERE fragment AND-combined with the user WHERE.

        Subclasses override this. The returned string must be a single boolean
        SQL predicate with no leading WHERE. Default is no extra filter.
        """
        return ""

    def processAlgorithm(self, parameters, context, feedback):
        from ..helpers.data_base import (
            get_geo_column_type,
            get_srid_from_table_geo_column,
            get_type_from_table_geo_column,
        )
        from ..helpers.utils import get_auth_information
        from ..helpers.sql import (
            quote_identifier,
            quote_literal,
            predicate_has_statement_breakers,
        )
        from ..helpers.mappings import create_qgs_field
        from ..managers.sf_connection_manager import SFConnectionManager, build_op_tag

        connection_name = self.parameterAsString(parameters, self.CONNECTION, context)
        schema = self.parameterAsString(parameters, self.SCHEMA, context)
        table = self.parameterAsString(parameters, self.TABLE, context)
        geo_col = self.parameterAsString(parameters, self.GEO_COLUMN, context)
        where = self.parameterAsString(parameters, self.WHERE_CLAUSE, context)
        limit = self.parameterAsInt(parameters, self.LIMIT, context)

        auth = get_auth_information(connection_name)
        mgr = SFConnectionManager.get_instance()
        if mgr.get_connection(connection_name) is None:
            mgr.connect(connection_name, auth)

        ctx_info = {
            "connection_name": connection_name,
            "database_name": auth.get("database", ""),
            "schema_name": schema,
            "table_name": table,
        }

        geo_column_type = get_geo_column_type(geo_col, ctx_info) or "GEOGRAPHY"

        if geo_column_type == "GEOMETRY":
            try:
                srid = get_srid_from_table_geo_column(geo_col, table, ctx_info) or 4326
            except Exception:
                srid = 4326
        else:
            srid = 4326

        try:
            geo_types = get_type_from_table_geo_column(geo_col, table, ctx_info)
        except Exception:
            geo_types = []
        wkb_type = _pick_wkb_type(geo_types)
        feedback.pushInfo(
            f"Detected geo column type={geo_column_type}, srid={srid}, "
            f"geometry types={geo_types or 'unknown'}"
        )

        extra_where = self._extra_where(
            parameters, context, feedback, geo_column_type, srid
        )

        fq_table = f"{quote_identifier(schema)}.{quote_identifier(table)}"

        col_query = (
            f"SELECT COLUMN_NAME, DATA_TYPE "  # nosec B608 - values escaped via quote_literal
            f"FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_SCHEMA ILIKE {quote_literal(schema)} "
            f"AND TABLE_NAME ILIKE {quote_literal(table)} "
            f"ORDER BY ORDINAL_POSITION"
        )
        col_cursor = mgr.execute_query(
            connection_name, col_query, {"schema_name": schema},
            op_tag=build_op_tag("proc_import", connection_name=connection_name),
        )
        col_rows = col_cursor.fetchall() if col_cursor else []
        if col_cursor:
            col_cursor.close()

        fields = QgsFields()
        type_map = {
            "NUMBER": QMetaType.Type.Double,
            "FLOAT": QMetaType.Type.Double,
            "TEXT": QMetaType.Type.QString,
            "VARCHAR": QMetaType.Type.QString,
            "BOOLEAN": QMetaType.Type.Bool,
            "DATE": QMetaType.Type.QDate,
            "TIME": QMetaType.Type.QTime,
            "TIMESTAMP_NTZ": QMetaType.Type.QDateTime,
            "TIMESTAMP_LTZ": QMetaType.Type.QDateTime,
            "TIMESTAMP_TZ": QMetaType.Type.QDateTime,
        }

        col_names = []
        for col_name, col_type in col_rows:
            if col_name.upper() == geo_col.upper():
                continue
            qt_type = type_map.get(col_type, QMetaType.Type.QString)
            fields.append(create_qgs_field(col_name, qt_type))
            col_names.append(col_name)

        select_cols = ", ".join(quote_identifier(c) for c in col_names)
        # CTAS keeps native geo column; download path projects ST_ASWKB.
        geo_select_download = f"ST_ASWKB({quote_identifier(geo_col)}) AS _wkb"
        geo_select_ctas = quote_identifier(geo_col)
        if select_cols:
            sql_download = (
                f"SELECT {select_cols}, {geo_select_download} FROM {fq_table}"  # nosec B608
            )
            sql_ctas = (
                f"SELECT {select_cols}, {geo_select_ctas} FROM {fq_table}"  # nosec B608
            )
        else:
            sql_download = f"SELECT {geo_select_download} FROM {fq_table}"  # nosec B608
            sql_ctas = f"SELECT {geo_select_ctas} FROM {fq_table}"  # nosec B608

        conditions = []
        if extra_where:
            conditions.append(f"({extra_where})")
        if where:
            if predicate_has_statement_breakers(where):
                raise QgsProcessingException(
                    "The WHERE clause contains disallowed SQL tokens "
                    "(comments, statement terminators, or set operators such "
                    "as UNION). Please provide a single boolean predicate."
                )
            conditions.append(f"({where})")
        if conditions:
            where_sql = " WHERE " + " AND ".join(conditions)
            sql_download += where_sql
            sql_ctas += where_sql
        if limit > 0:
            limit_sql = f" LIMIT {limit}"
            sql_download += limit_sql
            sql_ctas += limit_sql

        output_table = (
            self.parameterAsString(parameters, self.OUTPUT_TABLE, context) or ""
        ).strip()
        if output_table:
            if "." in output_table:
                schema_part, table_part = output_table.split(".", 1)
                dest = (
                    f"{quote_identifier(schema_part.strip())}."
                    f"{quote_identifier(table_part.strip())}"
                )
            else:
                dest = f"{quote_identifier(schema)}.{quote_identifier(output_table)}"
            ctas = f"CREATE OR REPLACE TABLE {dest} AS {sql_ctas}"  # nosec B608 - dest quoted; sql_ctas built from quoted identifiers
            feedback.pushInfo(f"Executing CTAS: {ctas}")
            ctas_cur = mgr.execute_query(
                connection_name, ctas, {"schema_name": schema},
                op_tag=build_op_tag(
                    "proc_import_ctas", connection_name=connection_name
                ),
            )
            if ctas_cur:
                ctas_cur.close()
            feedback.pushInfo(f"Created Snowflake table {dest}")
            return {}

        crs = QgsCoordinateReferenceSystem.fromEpsgId(int(srid))
        (sink, dest_id) = self.parameterAsSink(
            parameters, self.OUTPUT, context,
            fields, wkb_type, crs,
        )
        if wkb_type == QgsWkbTypes.Type.GeometryCollection:
            # QGIS leaves GeometryCollection memory layers without a layer CRS
            # (only the provider has it), so set it explicitly.
            out_layer = context.getMapLayer(dest_id)
            if out_layer is not None:
                out_layer.setCrs(crs)

        from ..helpers.limits import IMPORT_FETCHMANY_SIZE

        feedback.pushInfo(f"Executing: {sql_download}")
        row_cursor = mgr.execute_query(
            connection_name, sql_download, {"schema_name": schema},
            op_tag=build_op_tag("proc_import", connection_name=connection_name),
        )
        written = 0
        skipped = 0
        total = 0
        try:
            while row_cursor is not None:
                if feedback.isCanceled():
                    break
                batch = row_cursor.fetchmany(IMPORT_FETCHMANY_SIZE)
                if not batch:
                    break
                for row in batch:
                    total += 1
                    if feedback.isCanceled():
                        break

                    feat = QgsFeature(fields)
                    for j, val in enumerate(row[:-1]):
                        # Snowflake NUMBER columns come back as Decimal, and TIMESTAMP/
                        # DATE/TIME columns come back as Python datetime objects. The
                        # memory/OGR providers cannot store either raw Python type into
                        # their target field (the whole feature is silently rejected),
                        # so coerce them to the matching Qt type first.
                        if isinstance(val, Decimal):
                            val = float(val)
                        elif isinstance(val, datetime.datetime):
                            val = QDateTime(
                                QDate(val.year, val.month, val.day),
                                QTime(
                                    val.hour,
                                    val.minute,
                                    val.second,
                                    val.microsecond // 1000,
                                ),
                            )
                        elif isinstance(val, datetime.date):
                            val = QDate(val.year, val.month, val.day)
                        elif isinstance(val, datetime.time):
                            val = QTime(
                                val.hour,
                                val.minute,
                                val.second,
                                val.microsecond // 1000,
                            )
                        feat.setAttribute(j, val)

                    wkb = row[-1]
                    if wkb is not None:
                        geom = QgsGeometry()
                        geom.fromWkb(
                            bytes(wkb) if not isinstance(wkb, bytes) else wkb
                        )
                        if wkb_type == QgsWkbTypes.Type.GeometryCollection:
                            geom = _wrap_in_collection(geom)
                        feat.setGeometry(geom)

                    if sink.addFeature(feat):
                        written += 1
                    else:
                        skipped += 1
                        if skipped <= 5:
                            feedback.reportError(
                                f"Could not write feature at row {total} "
                                f"to the output layer"
                            )
                    if total % IMPORT_FETCHMANY_SIZE == 0:
                        feedback.setProgress(min(99, total // 100))
        finally:
            if row_cursor is not None:
                try:
                    row_cursor.close()
                except Exception:  # nosec B110 - best-effort cursor close
                    pass

        feedback.setProgress(100)
        if skipped > 5:
            feedback.reportError(f"{skipped} features in total could not be written")
        if written == 0 and total > 0:
            raise QgsProcessingException(
                f"None of the {total} fetched features could be written "
                f"to the output layer"
            )
        if skipped:
            feedback.pushInfo(
                f"Imported {written} of {total} features from {fq_table}"
            )
        else:
            feedback.pushInfo(f"Imported {total} features from {fq_table}")
        return {self.OUTPUT: dest_id}
