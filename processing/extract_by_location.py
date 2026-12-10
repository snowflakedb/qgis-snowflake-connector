"""Extract Snowflake table rows by location of a QGIS vector layer."""

import os

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterNumber,
    QgsProcessingParameterString,
    QgsProcessingParameterVectorLayer,
)
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QIcon

from .import_from_snowflake import ImportFromSnowflakeAlgorithm
from ..helpers.spatial_predicate import PREDICATES, PREDICATE_LABELS

_IMAGES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "images")


class ExtractByLocationAlgorithm(ImportFromSnowflakeAlgorithm):
    """Download Snowflake features that match a local filter geometry."""

    FILTER_LAYER = "FILTER_LAYER"
    SELECTED_ONLY = "SELECTED_ONLY"
    PREDICATE = "PREDICATE"
    DISTANCE = "DISTANCE"

    def name(self):
        return "extractbylocation"

    def displayName(self):
        return self.tr("Extract Snowflake table by location")

    def shortHelpString(self):
        return self.tr(
            "Downloads features from a Snowflake table into a local vector "
            "layer, filtered by a spatial predicate against a QGIS vector "
            "layer (or its selected features). Predicates are "
            "PRED(table_column, filter_geometry). ST_DWITHIN requires a "
            "positive distance (metres for GEOGRAPHY/H3; column CRS units "
            "for GEOMETRY)."
        )

    def icon(self):
        return QIcon(os.path.join(_IMAGES_DIR, "qgis_logo.svg"))

    def tr(self, string):
        return QCoreApplication.translate("Processing", string)

    def createInstance(self):
        return ExtractByLocationAlgorithm()

    def initAlgorithm(self, config=None):
        # Rebuild parameters so the filter-layer inputs appear before OUTPUT.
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
        self.addParameter(QgsProcessingParameterVectorLayer(
            self.FILTER_LAYER, self.tr("Filter layer"),
        ))
        self.addParameter(QgsProcessingParameterBoolean(
            self.SELECTED_ONLY,
            self.tr("Use selected features only"),
            defaultValue=False,
        ))
        self.addParameter(QgsProcessingParameterEnum(
            self.PREDICATE,
            self.tr("Spatial predicate"),
            options=list(PREDICATE_LABELS),
            defaultValue=0,
        ))
        self.addParameter(QgsProcessingParameterNumber(
            self.DISTANCE,
            self.tr(
                "Distance (metres for GEOGRAPHY/H3; CRS units for GEOMETRY; "
                "required for Within distance)"
            ),
            type=QgsProcessingParameterNumber.Type.Double,
            minValue=0,
            optional=True,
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
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.OUTPUT, self.tr("Output layer"),
        ))

    def checkParameterValues(self, parameters, context):
        ok, msg = super().checkParameterValues(parameters, context)
        if not ok:
            return ok, msg
        pred_idx = self.parameterAsEnum(parameters, self.PREDICATE, context)
        if 0 <= pred_idx < len(PREDICATES) and PREDICATES[pred_idx] == "ST_DWITHIN":
            if parameters.get(self.DISTANCE) is None:
                return False, self.tr(
                    "ST_DWITHIN requires a Distance greater than zero."
                )
            distance = self.parameterAsDouble(parameters, self.DISTANCE, context)
            if distance <= 0:
                return False, self.tr(
                    "ST_DWITHIN requires a Distance greater than zero."
                )
        return True, ""

    def _extra_where(self, parameters, context, feedback, geo_column_type, srid):
        from ..helpers.geometry_filter import (
            GeometryFilterError,
            GeometryFilterTooLargeError,
            collect_filter_geometry,
            format_wkt_sql_literal,
        )
        from ..helpers.spatial_predicate import build_spatial_predicate
        from ..helpers.sql import quote_identifier
        from ..local_grid.crs_resolver import resolve_srid_crs

        layer = self.parameterAsVectorLayer(parameters, self.FILTER_LAYER, context)
        if layer is None or not layer.isValid():
            raise QgsProcessingException(
                "A valid filter vector layer is required."
            )

        selected_only = self.parameterAsBoolean(
            parameters, self.SELECTED_ONLY, context
        )
        pred_idx = self.parameterAsEnum(parameters, self.PREDICATE, context)
        if pred_idx < 0 or pred_idx >= len(PREDICATES):
            raise QgsProcessingException("Invalid spatial predicate.")
        predicate = PREDICATES[pred_idx]

        distance = None
        if predicate == "ST_DWITHIN":
            if parameters.get(self.DISTANCE) is None:
                raise QgsProcessingException(
                    "ST_DWITHIN requires a Distance greater than zero."
                )
            distance = self.parameterAsDouble(parameters, self.DISTANCE, context)
            if distance <= 0:
                raise QgsProcessingException(
                    "ST_DWITHIN requires a Distance greater than zero."
                )

        local_xy = False
        if geo_column_type == "GEOMETRY":
            # Mine-grid mapping, then EPSG:<srid>. An unresolved SRID (for
            # example 0) is a local Cartesian grid: use the filter geometry
            # as-is with no transform.
            connection_name = self.parameterAsString(
                parameters, self.CONNECTION, context
            )
            target_crs = resolve_srid_crs(connection_name, srid)
            local_xy = not target_crs.isValid()
            require_lonlat = False
        else:
            target_crs = QgsCoordinateReferenceSystem("EPSG:4326")
            require_lonlat = True

        try:
            wkt, info = collect_filter_geometry(
                layer,
                selected_only=selected_only,
                target_crs=target_crs,
                require_lonlat=require_lonlat,
                allow_simplify=False,
                local_xy=local_xy,
            )
        except GeometryFilterTooLargeError as exc:
            raise QgsProcessingException(
                f"{exc} Simplify the filter layer or select fewer features "
                f"(temp-table upload is not available in Processing yet)."
            ) from exc
        except GeometryFilterError as exc:
            raise QgsProcessingException(str(exc)) from exc

        feedback.pushInfo(
            f"Filter geometry: {info.feature_count} feature(s), "
            f"{info.wkb_type_name or 'geometry'}, {info.wkt_chars:,} WKT characters"
        )

        geo_col = self.parameterAsString(parameters, self.GEO_COLUMN, context)
        quoted_geom = quote_identifier(geo_col)
        literal = format_wkt_sql_literal(wkt, preview=False)
        try:
            return build_spatial_predicate(
                quoted_geom,
                literal,
                geo_column_type,
                srid,
                predicate=predicate,
                distance=distance,
            )
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc
