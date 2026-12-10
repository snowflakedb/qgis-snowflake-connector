# standard
from __future__ import (
    annotations,  # used to manage type annotation for method that return Self in Python < 3.11
)

from typing import Any, Callable

from qgis.PyQt.QtCore import QDate, QDateTime, QMetaType, QTime

# PyQGIS
from ..helpers.limits import limit_size_for_type
from ..helpers.sql import quote_identifier
from ..helpers.expression_compiler import compile_expression_to_sql
from ..managers.sf_connection_manager import build_op_tag
from ..providers.sf_feature_source import SFFeatureSource
from qgis.core import (
    QgsAbstractFeatureIterator,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsMessageLog,
    QgsVectorDataProvider,
    Qgis,
)
from ..helpers.mappings import mapping_geometry_type_to_dimension


def _rect_is_valid_lonlat(rect) -> bool:
    """Return True when every corner of ``rect`` falls inside the WGS84
    lon/lat range, so it can be safely wrapped in ``ST_GEOGRAPHYFROMWKT``
    without Snowflake rejecting it as an invalid Lng/Lat pair.
    """
    return (
        -180.0 <= rect.xMinimum() <= 180.0
        and -180.0 <= rect.xMaximum() <= 180.0
        and -90.0 <= rect.yMinimum() <= 90.0
        and -90.0 <= rect.yMaximum() <= 90.0
    )


def _should_use_h3_coverage(rect, resolution) -> bool:
    """True when H3_COVERAGE(_STRINGS) is safer than per-row boundary intersects.

    Fine resolutions over large viewports can produce huge covering arrays;
    fall back to ``ST_INTERSECTS(H3_CELL_TO_BOUNDARY(...))`` in those cases.
    """
    if resolution is None:
        return False
    try:
        res = int(resolution)
    except (TypeError, ValueError):
        return False
    if res < 0:
        return False
    lon = abs(rect.xMaximum() - rect.xMinimum())
    lat = abs(rect.yMaximum() - rect.yMinimum())
    area = lon * lat
    if res <= 7:
        return area <= 25.0
    if res <= 9:
        return area <= 2.0
    if res <= 11:
        return area <= 0.25
    return area <= 0.05


def _should_preload_feature_cache(
    edit_capable: bool,
    features_loaded: bool,
    extent_mode: bool,
    viewport_candidate: bool,
    identity_transform: bool,
    is_filtered_request: bool,
) -> bool:
    """True when a filtered request must first load the shared feature cache.

    Feature ids are positions in the shared cache, and edits resolve ids
    through it. A filtered query numbers its own rows 0..n, so on an
    edit-capable layer the request is served from the cache instead, which
    keeps every request on the same numbering.
    """
    return (
        edit_capable
        and is_filtered_request
        and not features_loaded
        and not extent_mode
        and not viewport_candidate
        and identity_transform
    )


def _is_geometry_collection_wkb(wkb) -> bool:
    """True when ``wkb`` (ISO/EWKB bytes) is a GeometryCollection.

    The layer type filter is ``ST_DIMENSION(geom) = n``, which also accepts
    collections whose largest member has that dimension; those do not belong
    to a single-type layer, so the iterator skips them client side.
    """
    if not wkb or len(wkb) < 5:
        return False
    byteorder = "little" if wkb[0] == 1 else "big"
    geom_type = int.from_bytes(wkb[1:5], byteorder)
    # Strip EWKB flag bits, then ISO Z/M/ZM offsets (1000/2000/3000).
    return (geom_type & 0x0FFFFFFF) % 1000 == 7


def _h3_viewport_predicate(quoted_geom: str, filter_rect, provider) -> str:
    """Build an H3 map-extent SQL predicate (coverage when viable, else boundary)."""
    wkt = filter_rect.asWktPolygon()
    resolution = getattr(provider, "_h3_resolution", None)
    if _should_use_h3_coverage(filter_rect, resolution):
        res = int(resolution)
        if getattr(provider, "_geo_column_type", "") == "TEXT":
            return (
                f"ARRAY_CONTAINS({quoted_geom}::VARIANT, "
                f"H3_COVERAGE_STRINGS(ST_GEOGRAPHYFROMWKT('{wkt}'), {res}))"
            )
        return (
            f"ARRAY_CONTAINS({quoted_geom}::VARIANT, "
            f"H3_COVERAGE(ST_GEOGRAPHYFROMWKT('{wkt}'), {res}))"
        )
    return (
        f"ST_INTERSECTS(H3_CELL_TO_BOUNDARY({quoted_geom}), "
        f"ST_GEOGRAPHYFROMWKT('{wkt}'))"
    )


class SFFeatureIterator(QgsAbstractFeatureIterator):
    def __init__(
        self,
        source: SFFeatureSource,
        request: QgsFeatureRequest,
    ):
        self._cursor_batch_rows = []
        super().__init__(request)
        self._provider = source.get_provider()
        # Initialized unconditionally: nextFeatureFilterExpression() reads
        # self._expression even when the provider's features are already cached
        # (the block below that would otherwise set it is skipped). See issue #119.
        self._expression = ""
        # Only a full, unfiltered load may populate the provider-shared cache
        # and mark the layer loaded. A per-request filter (spatial rect, fid,
        # pushed-down expression) must stream one-shot, otherwise the first
        # filtered render would permanently cap the layer to that subset.
        self._should_cache_features = False
        # Initialized unconditionally: fetchFeature() reads self._target_fids
        # even when __init__ returns early (invalid provider / CRS exception).
        self._target_fids = None

        self._request = request if request is not None else QgsFeatureRequest()
        self._transform = QgsCoordinateTransform()

        if (
            self._request.destinationCrs().isValid()
            and self._request.destinationCrs() != source._provider.crs()
        ):
            self._transform = QgsCoordinateTransform(
                source._provider.crs(),
                self._request.destinationCrs(),
                self._request.transformContext(),
            )

        try:
            filter_rect = self.filterRectToSourceCrs(self._transform)
        except QgsCsException:
            self.close()
            return

        if not self._provider.isValid():
            return

        if getattr(self._provider, "_load_all_rows", False):
            self._provider._features_loaded = False
            self._provider._features = []

        # Map-extent loading (#106): never use the shared full-layer cache.
        # Each request streams against the current render rectangle.
        # Limited (sampled) layers also use extent-style viewport fetches when
        # the canvas supplies a filterRect, so pan/zoom is not a random SAMPLE.
        self._extent_mode = bool(getattr(self._provider, "_extent_mode", False))
        self._limited_unordered = bool(
            getattr(self._provider, "_is_limited_unordered", False)
        )
        self._viewport_candidate = (
            self._limited_unordered and not filter_rect.isNull()
        )
        self._use_extent_style_fetch = False
        self._serving_extent_cache = False
        self._populate_extent_cache = False

        # FilterFid/FilterFids cannot be resolved in SQL: feature ids are the
        # 0-based fetch order of the result set (f.setId(self._index)), not the
        # primary key. Capture the requested fids and make sure the in-memory
        # cache exists so fetchFeature() can resolve them locally.
        ftype = self._request.filterType()
        if ftype in (
            QgsFeatureRequest.FilterType.FilterFid,
            QgsFeatureRequest.FilterType.FilterFids,
        ):
            self._target_fids = (
                [self._request.filterFid()]
                if ftype == QgsFeatureRequest.FilterType.FilterFid
                else list(self._request.filterFids())
            )
            if self._extent_mode or (
                self._viewport_candidate
                and self._provider._extent_cache_key is not None
            ):
                # Resolve fids only from a completed extent-cache snapshot.
                if self._provider._extent_cache_key is not None:
                    self._serving_extent_cache = True
                self._index = 0
                return
            elif not self._provider._features_loaded:
                for _ in self._provider.getFeatures(QgsFeatureRequest()):
                    pass

        # Edit-capable layers: ids of a filtered query would be positions in
        # that query's own result, not in the cache edits resolve them through.
        # Load the full cache first so the request below is served from it.
        if self._request.filterType() not in (
            QgsFeatureRequest.FilterType.FilterFid,
            QgsFeatureRequest.FilterType.FilterFids,
        ):
            request_flags = self._request.flags()
            expression_filter = (
                self._request.filterType()
                == QgsFeatureRequest.FilterType.FilterExpression
                and bool(self._request.filterExpression().expression())
            )
            is_filtered_request = (
                not filter_rect.isNull()
                or expression_filter
                or bool(request_flags & QgsFeatureRequest.Flag.NoGeometry)
                or bool(request_flags & QgsFeatureRequest.Flag.SubsetOfAttributes)
            )
            if (
                is_filtered_request
                and not self._provider._features_loaded
                and _should_preload_feature_cache(
                    edit_capable=bool(
                        self._provider.capabilities()
                        & QgsVectorDataProvider.Capability.ChangeAttributeValues
                    ),
                    features_loaded=self._provider._features_loaded,
                    extent_mode=self._extent_mode,
                    viewport_candidate=self._viewport_candidate,
                    identity_transform=self._transform.isShortCircuited(),
                    is_filtered_request=is_filtered_request,
                )
            ):
                for _ in self._provider.getFeatures(QgsFeatureRequest()):
                    pass

        # Serve a previous map-extent / viewport result when the key matches.
        if (
            (self._extent_mode or self._viewport_candidate)
            and not filter_rect.isNull()
            and self._provider._extent_cache_key is not None
        ):
            cache_key = self._build_extent_cache_key(filter_rect)
            if cache_key == self._provider._extent_cache_key:
                self._serving_extent_cache = True
                self._index = 0
                return

        # Shared full-layer cache is only used when map-extent loading is off
        # and we are not doing a limited-layer viewport re-fetch.
        if (
            self._extent_mode
            or not self._provider._features_loaded
            or self._viewport_candidate
        ):
            geom_column = self._provider.get_geometry_column()

            # Mapping between the field type and the conversion function
            attributes_conversion_functions: dict[QMetaType, Callable[[Any], Any]] = {
                QMetaType.Type.QDate: QDate,
                QMetaType.Type.QTime: QTime,
                QMetaType.Type.QDateTime: QDateTime,
                QMetaType.Type.Double: float,
            }

            self._attributes_converters = {}
            for idx in range(len(self._provider.fields())):
                self._attributes_converters[idx] = lambda x: x

            # Check if field needs to be converted
            self._attributes_need_conversion = False
            for field_type, converter in attributes_conversion_functions.items():
                for index in self._provider.get_field_index_by_type(field_type):
                    self._attributes_need_conversion = True
                    self._attributes_converters[index] = converter

            # Fields list that needs to be retrieved
            self._request_sub_attributes = (
                self._request.flags() & QgsFeatureRequest.Flag.SubsetOfAttributes
            )
            if (
                self._request_sub_attributes
                and not self._provider.subsetString()
                and len(self._request.subsetOfAttributes()) > 0
            ):
                # A column subset (graduated/categorized classification) is not
                # a full load and must not be written to the shared cache.
                self._partial_attributes = True
                idx_required = [idx for idx in self._request.subsetOfAttributes()]

                # The primary key column must be added if it is not present in the field list.
                if (
                    self._provider.primary_key() != ""
                    and self._provider.primary_key() not in idx_required
                ):
                    idx_required.append(self._provider.primary_key())

                list_field_names = [
                    self._provider.fields()[idx].name()
                    for idx in idx_required
                ]
            else:
                self._partial_attributes = False
                list_field_names = [
                    field.name() for field in self._provider.fields()
                ]

            # The ST_ASWKB geometry column is projected immediately after the
            # attribute columns, so its position in the result is the field
            # count. The projection itself is assembled as a list further down
            # (so the primary key is never duplicated).
            self.index_geom_column = len(list_field_names)

            # FilterFid/FilterFids are handled from the in-memory cache (see the
            # top of __init__), never pushed down to SQL, because feature ids are
            # fetch-order positions rather than primary-key values.
            where_clause_list = []

            self._expression = ""
            # Apply the filter expression. The raw QGIS expression text is
            # attacker-influenceable (persisted in project files), so it is
            # compiled to SQL through a whitelist compiler; anything that does
            # not fully compile is NOT pushed down (QGIS filters client-side).
            if self._request.filterType() == QgsFeatureRequest.FilterType.FilterExpression:
                expression = self._request.filterExpression().expression()
                if expression:
                    compiled = compile_expression_to_sql(
                        expression, self._provider._fields
                    )
                    if compiled:
                        self._expression = compiled
                        where_clause_list.append(compiled)
                    else:
                        QgsMessageLog.logMessage(
                            "Filter expression could not be safely compiled to "
                            "SQL; running without pushdown.",
                            "Snowflake Plugin",
                            Qgis.MessageLevel.Info,
                        )

            # Apply the subset string filter. setSubsetString() stores the
            # compiler-validated, fully-quoted predicate separately from the
            # user-facing expression, so it is safe to append verbatim here.
            compiled_subset = self._provider.compiledSubsetString()
            if compiled_subset:
                where_clause_list.append(compiled_subset)

            # Attribute-only tables (#105) have no geometry column.
            has_geometry = bool(geom_column)

            # Apply the geometry filter
            quoted_geom = quote_identifier(geom_column) if has_geometry else ""
            filter_geom_clause = ""
            if has_geometry and not filter_rect.isNull():
                if self._provider._geo_column_type == "GEOMETRY":
                    srid = getattr(self._provider, "_srid", None) or 0
                    try:
                        srid_int = int(srid)
                    except (TypeError, ValueError):
                        srid_int = 0
                    if srid_int:
                        filter_geom_clause = (
                            f'ST_INTERSECTS({quoted_geom}, '
                            f"ST_GEOMETRYFROMWKT('{filter_rect.asWktPolygon()}', "
                            f"{srid_int}))"
                        )
                    else:
                        filter_geom_clause = (
                            f'ST_INTERSECTS({quoted_geom}, '
                            f"ST_GEOMETRYFROMWKT('{filter_rect.asWktPolygon()}'))"
                        )
                elif self._provider._geo_column_type == "GEOGRAPHY":
                    # ST_GEOGRAPHYFROMWKT requires valid WGS84 lon/lat. If the
                    # rect from QGIS is outside that range (e.g. the transform
                    # from the canvas CRS silently failed), skip the pushdown
                    # rather than erroring on every fetch.
                    if _rect_is_valid_lonlat(filter_rect):
                        filter_geom_clause = (
                            f'ST_INTERSECTS({quoted_geom}, '
                            f"ST_GEOGRAPHYFROMWKT('{filter_rect.asWktPolygon()}'))"
                        )
                    else:
                        QgsMessageLog.logMessage(
                            f"Skipping spatial filter pushdown: rect "
                            f"{filter_rect.toString()} is outside WGS84 lon/lat "
                            f"range (GEOGRAPHY column {quoted_geom}).",
                            "Snowflake Plugin",
                            Qgis.MessageLevel.Warning,
                        )
                elif self._provider._geo_column_type in ["NUMBER", "TEXT"]:
                    if _rect_is_valid_lonlat(filter_rect):
                        filter_geom_clause = _h3_viewport_predicate(
                            quoted_geom, filter_rect, self._provider
                        )
                    else:
                        QgsMessageLog.logMessage(
                            f"Skipping spatial filter pushdown: rect "
                            f"{filter_rect.toString()} is outside WGS84 lon/lat "
                            f"range (H3 column {quoted_geom}).",
                            "Snowflake Plugin",
                            Qgis.MessageLevel.Warning,
                        )
                if filter_geom_clause != "":
                    filter_geom_clause = f"and {filter_geom_clause}"

            # Viewport-style fetch: explicit extent_mode, or a limited layer
            # with a successful spatial pushdown for the canvas rectangle.
            self._use_extent_style_fetch = self._extent_mode or (
                self._limited_unordered
                and has_geometry
                and not filter_rect.isNull()
                and filter_geom_clause != ""
            )

            # Entered only for a viewport candidate but spatial pushdown failed:
            # prefer an already-loaded shared sample over another SAMPLE query.
            if (
                self._viewport_candidate
                and not self._use_extent_style_fetch
                and not self._extent_mode
                and self._provider._features_loaded
            ):
                self._index = 0
                return

            # A query is only safe to cache into the provider-shared feature
            # list when it carried no per-request row filter and returned the
            # full geometry and attribute set. Otherwise a filtered render, a
            # NoGeometry scan, or a single-column classification pass would
            # poison the cache and cap every later request to that subset.
            # subsetString() is a stable provider-level filter (reloadData()
            # clears the cache when it changes), so it is intentionally not
            # part of this check. Map-extent / viewport-style loading never
            # writes the shared cache.
            self._request_no_geometry = (
                not has_geometry
                or bool(self._request.flags() & QgsFeatureRequest.Flag.NoGeometry)
            )
            self._should_cache_features = (
                not self._use_extent_style_fetch
                and not getattr(self._provider, "_load_all_rows", False)
                and self._target_fids is None
                and self._expression == ""
                and filter_geom_clause == ""
                and not self._request_no_geometry
                and not self._partial_attributes
            )
            # Feature ids are this fetch's 0-based order. Drop rows left by an
            # earlier fetch that was closed before it finished, or cache index
            # N would no longer be feature id N.
            if self._should_cache_features:
                self._provider._features = []
            # Accumulate locally; publish only when the cursor is exhausted.
            self._populate_extent_cache = (
                self._use_extent_style_fetch
                and has_geometry
                and not filter_rect.isNull()
            )
            self._extent_cache_buffer = []
            self._extent_cache_pending_key = (
                self._build_extent_cache_key(filter_rect)
                if self._populate_extent_cache
                else None
            )
            self._extent_limit_n = None

            # Raw rows: attribute columns plus the untouched geometry column
            # (aliased so an H3 column that is also an attribute does not
            # collide). Every filter runs here, on the table columns. The
            # SAMPLE / LIMIT below then trims these raw rows BEFORE the
            # ST_ASWKB / H3 boundary projections are evaluated, so geometry
            # functions only run on the rows actually returned.
            raw_geom_alias = "sfgeomrawauto"
            project_geometry = has_geometry and not self._request_no_geometry

            # Geometry projection on top of the (sampled) raw rows. For H3
            # (NUMBER/TEXT) the layer renders the cell boundary, so the WKB
            # comes from H3_CELL_TO_BOUNDARY and the raw cell id/value follows
            # it; otherwise it is a single ST_ASWKB.
            geom_select_parts = []
            if project_geometry:
                if self._provider._geo_column_type == "TEXT":
                    geom_select_parts = [
                        f"ST_ASWKB(H3_CELL_TO_BOUNDARY({raw_geom_alias}))",
                        raw_geom_alias,
                    ]
                elif self._provider._geo_column_type == "NUMBER":
                    geom_select_parts = [
                        f"ST_ASWKB(H3_CELL_TO_BOUNDARY({raw_geom_alias}))",
                        f"H3_INT_TO_STRING({raw_geom_alias})",
                    ]
                else:
                    geom_select_parts = [f"ST_ASWKB({raw_geom_alias})"]

            # SNOW-4134145 follow-up: the declared primary key is already part of
            # the attribute projection, so it is never re-selected (a duplicate
            # output column makes an outer ``WHERE <pk>`` ambiguous). Feature
            # ids are fetch-order positions, so no synthetic row number is
            # needed either (it forced a global window before LIMIT/SAMPLE).
            quoted_fields = [quote_identifier(n) for n in list_field_names]
            raw_select = ", ".join(
                quoted_fields
                + ([f"{quoted_geom} as {raw_geom_alias}"] if project_geometry else [])
            )

            # Rows whose geometry is a GeometryCollection are skipped client
            # side, since ST_DIMENSION cannot exclude them (see fetchFeature).
            self._skip_geometry_collections = False

            if has_geometry:
                if self._provider._geo_column_type in ["NUMBER", "TEXT"]:
                    # Load-time SFH3VectorDataProvider probe already validated
                    # the column; skip per-fetch H3_IS_VALID_CELL when trusted.
                    if getattr(self._provider, "_h3_trusted", False):
                        filter_geo_type = f"{quoted_geom} IS NOT NULL"
                    else:
                        filter_geo_type = f"H3_IS_VALID_CELL({quoted_geom})"
                elif getattr(self._provider, "_single_geom_layer", False) or not (
                    self._provider._geometry_type or ""
                ).strip():
                    # Single-geometry-family layers (and incomplete URIs with a
                    # blank geometry_type) need only a NULL check.
                    filter_geo_type = f"{quoted_geom} IS NOT NULL"
                else:
                    # Same predicate featureCount()/extent() use (ST_DIMENSION
                    # for the known families).
                    filter_geo_type = self._provider._geometry_type_filter()
                    self._skip_geometry_collections = (
                        self._provider._geometry_type
                        in mapping_geometry_type_to_dimension
                    )

                raw_where = f"{filter_geo_type} {filter_geom_clause}"
                for clause in where_clause_list:
                    raw_where += f" and ({clause})"
                raw_query = (
                    f"select {raw_select} "  # nosec B608 - from_clause pre-quoted; fragments built from quoted identifiers and validated fragments
                    f"from {self._provider._from_clause} where {raw_where}"
                )
            else:
                # Attribute-only table (#105): no ST_* projection or type filter.
                raw_query = (
                    f"select {raw_select} "  # nosec B608 - from_clause pre-quoted; attribute names quoted via quote_identifier
                    f"from {self._provider._from_clause}"
                )
                if where_clause_list:
                    raw_query += " where " + " and ".join(
                        f"({clause})" for clause in where_clause_list
                    )

            geo_type_for_limit = self._provider._geo_column_type or ""
            if self._use_extent_style_fetch:
                # Viewport fetch: ST_INTERSECTS is already in raw_query.
                # Live extent_mode uses LIMIT; limited (sampled) layers use
                # SAMPLE so the visible extent gets a random subset (#135).
                limit_n = limit_size_for_type(geo_type_for_limit)
                self._extent_limit_n = int(limit_n)
                if self._extent_mode:
                    trimmed_query = (
                        f"select * from ({raw_query}) LIMIT {int(limit_n)}"  # nosec B608 - raw_query uses quoted identifiers; limit_n is an int
                    )
                else:
                    trimmed_query = (
                        f"select * from ({raw_query}) SAMPLE ({int(limit_n)} ROWS)"  # nosec B608 - raw_query uses quoted identifiers; limit_n is an int
                    )
            elif self._provider._is_limited_unordered:
                # A7: whole-table SAMPLE when there is no canvas filterRect
                # (attribute table, or no map extent available).
                sample_n = limit_size_for_type(geo_type_for_limit)
                trimmed_query = (
                    f"select * from ({raw_query}) SAMPLE ({sample_n} ROWS)"  # nosec B608 - raw_query is built from quoted identifiers / validated fragments; sample_n is an int
                )
            else:
                trimmed_query = raw_query

            if geom_select_parts:
                self.final_query = (
                    f"select {', '.join(quoted_fields + geom_select_parts)} "  # nosec B608 - quoted identifiers and fixed geometry functions
                    f"from ({trimmed_query})"
                )
            else:
                self.final_query = trimmed_query

            self._result = self._provider.connection_manager.execute_query(
                connection_name=self._provider._connection_name,
                query=self.final_query,
                context_information=self._provider._context_information,
                op_tag=build_op_tag(
                    "features",
                    connection_name=self._provider._connection_name,
                    schema=self._provider._schema_name,
                    table=self._provider._table_name,
                ),
            )
            self._col_index_by_name = {
                desc.name: idx
                for idx, desc in enumerate(self._result.description)
            }
            self._fetch_batch_size = (
                50_000
                if getattr(self._provider, "_load_all_rows", False)
                else 5_000
            )
        self._index = 0

    def _build_extent_cache_key(self, filter_rect) -> str:
        """Stable key for the last map-extent fetch.

        Includes the attribute subset, NoGeometry flag, and destination CRS so
        a partial or reprojected request cannot poison a later full request.
        """
        expression = ""
        if self._request.filterType() == QgsFeatureRequest.FilterType.FilterExpression:
            expr = self._request.filterExpression()
            if expr is not None:
                expression = expr.expression() or ""
        # Cache key uses the user-facing expression (stable across recompile).
        subset = self._provider.subsetString() or ""
        no_geom = bool(
            self._request.flags() & QgsFeatureRequest.Flag.NoGeometry
        )
        attrs = ""
        if self._request.flags() & QgsFeatureRequest.Flag.SubsetOfAttributes:
            attrs = ",".join(str(i) for i in sorted(self._request.subsetOfAttributes()))
        dest_crs = ""
        try:
            crs = self._request.destinationCrs()
            if crs is not None and crs.isValid():
                dest_crs = crs.authid() or ""
        except Exception:
            dest_crs = ""
        return (
            f"{filter_rect.asWktPolygon()}|{subset}|{expression}|"
            f"nog={int(no_geom)}|attrs={attrs}|crs={dest_crs}"
        )

    def _publish_extent_cache_if_complete(self) -> None:
        """Atomically publish the local buffer once the cursor is exhausted."""
        if not getattr(self, "_populate_extent_cache", False):
            return
        key = getattr(self, "_extent_cache_pending_key", None)
        buffer = getattr(self, "_extent_cache_buffer", None)
        if key is None or buffer is None:
            return
        self._provider._extent_cache_features = list(buffer)
        self._provider._extent_cache_key = key
        limit_n = getattr(self, "_extent_limit_n", None)
        if limit_n is not None and len(buffer) >= limit_n:
            QgsMessageLog.logMessage(
                f"Map-extent fetch hit the row LIMIT ({limit_n}); "
                "the map may show a truncated subset of matching features.",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
        self._populate_extent_cache = False

    def _copy_cached_feature(self, local_feature: QgsFeature, f: QgsFeature) -> None:
        f.setFields(self._provider.fields())
        f.setGeometry(local_feature.geometry())
        f.setId(local_feature.id())
        f.setAttributes(local_feature.attributes())
        f.setValid(True)

    def fetchFeature(self, f: QgsFeature) -> bool:
        """fetch next feature, return true on success

        :param f: Next feature
        :type f: QgsFeature
        :return: True if success
        :rtype: bool
        """
        try:
            if self._serving_extent_cache:
                if (
                    not self._provider.isValid()
                    or self._provider._extent_cache_key is None
                ):
                    f.setValid(False)
                    return False
                features = self._provider._extent_cache_features
                if self._target_fids is not None:
                    while self._index < len(self._target_fids):
                        fid = self._target_fids[self._index]
                        self._index += 1
                        if fid < 0 or fid >= len(features):
                            continue
                        self._copy_cached_feature(features[fid], f)
                        return True
                    f.setValid(False)
                    return False
                if self._index < 0 or self._index >= len(features):
                    f.setValid(False)
                    return False
                self._copy_cached_feature(features[self._index], f)
                self._index += 1
                return True

            if (
                self._provider._features_loaded
                and not self._extent_mode
                and not getattr(self, "_use_extent_style_fetch", False)
            ):
                if not self._provider.isValid():
                    f.setValid(False)
                    return False

                features = self._provider._features
                filter_rect = self._request.filterRect()

                # FilterFid/FilterFids: feature ids are fetch-order positions
                # into the cached feature list, so resolve them directly. This
                # path manages its own index and returns immediately (it must
                # not fall through to the sequential increment below).
                if self._target_fids is not None:
                    while self._index < len(self._target_fids):
                        fid = self._target_fids[self._index]
                        self._index += 1
                        if fid < 0 or fid >= len(features):
                            continue
                        local_feature: QgsFeature = features[fid]
                        if (
                            filter_rect
                            and not filter_rect.isNull()
                            and not local_feature.geometry().intersects(filter_rect)
                        ):
                            continue
                        self._copy_cached_feature(local_feature, f)
                        return True
                    f.setValid(False)
                    return False

                if self._index < 0 or self._index >= len(features):
                    f.setValid(False)
                    return False

                local_feature: QgsFeature = features[self._index]

                while (
                    filter_rect
                    and not filter_rect.isNull()
                    and not local_feature.geometry().intersects(filter_rect)
                ):
                    self._index += 1
                    if self._index >= len(features):
                        f.setValid(False)
                        return False
                    local_feature = features[self._index]

                self._copy_cached_feature(local_feature, f)

            else:
                if not self._cursor_batch_rows:
                    self._cursor_batch_rows = self._result.fetchmany(
                        self._fetch_batch_size
                    )

                next_result = (
                    self._cursor_batch_rows.pop(0) if self._cursor_batch_rows else None
                )
                if (
                    getattr(self, "_skip_geometry_collections", False)
                    and not self._request_no_geometry
                ):
                    while next_result and _is_geometry_collection_wkb(
                        next_result[self.index_geom_column]
                    ):
                        if not self._cursor_batch_rows:
                            self._cursor_batch_rows = self._result.fetchmany(
                                self._fetch_batch_size
                            )
                        next_result = (
                            self._cursor_batch_rows.pop(0)
                            if self._cursor_batch_rows
                            else None
                        )

                if not next_result or not self._provider.isValid():
                    f.setValid(False)
                    if self._should_cache_features:
                        self._provider._features_loaded = True
                    if next_result is None and self._provider.isValid():
                        self._publish_extent_cache_if_complete()
                    return False

                f.setFields(self._provider.fields())

                if not self._request_no_geometry:
                    geometry = QgsGeometry()
                    geometry.fromWkb(next_result[self.index_geom_column])
                    f.setGeometry(geometry)
                    self.geometryToDestinationCrs(f, self._transform)

                # Feature ids are the 0-based iteration order of this result
                # set, NOT the table primary key. QGIS selection/editing use
                # these fids to index the provider's cached feature list; edits
                # then map fid -> cached feature -> primary key for the DML.
                f.setId(self._index)

                col_index_by_name = self._col_index_by_name
                if self._attributes_need_conversion:
                    if (
                        self._request_sub_attributes
                        and len(self._request.subsetOfAttributes()) > 0
                    ):
                        for idx, attr_idx in enumerate(
                            self._request.subsetOfAttributes()
                        ):
                            raw = next_result[idx]
                            attribute = (
                                None if raw is None
                                else self._attributes_converters[idx](raw)
                            )
                            f.setAttribute(attr_idx, attribute)
                    else:
                        for indx, field_name in enumerate(
                            self._provider.fields().names()
                        ):
                            try:
                                if (
                                    field_name == self._provider._column_geom
                                    and self._provider._geo_column_type
                                    not in ("NUMBER", "TEXT")
                                ):
                                    continue
                                col_idx = col_index_by_name.get(field_name)
                                if col_idx is None:
                                    continue
                                column_value = next_result[col_idx]
                                converted_attribute = (
                                    None if column_value is None
                                    else self._attributes_converters[indx](column_value)
                                )
                                f.setAttribute(indx, converted_attribute)
                            except Exception as e:
                                QgsMessageLog.logMessage(
                                    f"Feature Iterator Error - Conversion issue: {str(e)}",
                                    "Snowflake Plugin",
                                    Qgis.MessageLevel.Warning,
                                )

                else:
                    if (
                        self._request_sub_attributes
                        and len(self._request.subsetOfAttributes()) > 0
                    ):
                        for idx, attr_idx in enumerate(
                            self._request.subsetOfAttributes()
                        ):
                            f.setAttribute(attr_idx, next_result[idx])
                    else:
                        for indx, field_name in enumerate(
                            self._provider.fields().names()
                        ):
                            if (
                                field_name == self._provider._column_geom
                                and self._provider._geo_column_type
                                not in ("NUMBER", "TEXT")
                            ):
                                continue
                            col_idx = col_index_by_name.get(field_name)
                            if col_idx is None:
                                continue
                            f.setAttribute(indx, next_result[col_idx])
                f.setValid(True)
                if self._should_cache_features:
                    self._provider._features.append(QgsFeature(f))
                if getattr(self, "_populate_extent_cache", False):
                    self._extent_cache_buffer.append(QgsFeature(f))

            self._index += 1
        except Exception as e:
            # Do not publish a partial extent cache on error.
            self._populate_extent_cache = False
            QgsMessageLog.logMessage(
                f"Error fetching feature: {str(e)}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Critical,
            )
        return True

    def nextFeatureFilterExpression(self, f: QgsFeature) -> bool:
        if not self._expression:
            return super().nextFeatureFilterExpression(f)
        else:
            return self.fetchFeature(f)

    def __iter__(self) -> SFFeatureIterator:
        """Returns self as an iterator object"""
        self._index = 0
        return self

    def __next__(self) -> QgsFeature:
        """Returns the next value till current is lower than high"""
        if self._provider._features_loaded:
            if self._index < 0 or self._index > len(self._provider._features):
                f = QgsFeature()
                f.setValid(False)
                return f
            f = self._provider._features[self._index]
            self._index += 1
            return f
        else:
            f = QgsFeature()
            if not self.nextFeature(f):
                raise StopIteration
            else:
                return f

    def rewind(self) -> bool:
        """reset the iterator to the starting position"""
        if getattr(self, "_serving_extent_cache", False):
            self._index = 0
            return True
        if not getattr(self, "final_query", None):
            self._index = 0
            return False
        self._result = self._provider.connection_manager.execute_query(
            connection_name=self._provider._connection_name,
            query=self.final_query,
            context_information=self._provider._context_information,
            op_tag=build_op_tag(
                "features",
                connection_name=self._provider._connection_name,
                schema=self._provider._schema_name,
                table=self._provider._table_name,
            ),
        )
        self._provider._features = []
        self._provider._features_loaded = False
        self._extent_cache_buffer = []
        self._index = 0
        return True

    def close(self) -> bool:
        """end of iterating: free the resources / lock"""
        self._index = -1
        # Never publish a partial extent cache from an early close/cancel.
        self._populate_extent_cache = False
        # SNOW-3712076: release the server-side cursor so an abandoned/cancelled
        # render does not leak an open SnowflakeCursor on the singleton
        # connection.
        result = getattr(self, "_result", None)
        if result is not None:
            try:
                result.close()
            except Exception:  # nosec B110 - best-effort release of a server-side cursor during close(); a failure here must not raise from iterator teardown
                pass
            self._result = None
        return True
