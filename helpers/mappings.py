from qgis.core import Qgis, QgsField, QgsWkbTypes
from qgis.PyQt.QtCore import (QVariant,QMetaType)

from ..enums.snowflake_metadata_type import SnowflakeMetadataType


def create_qgs_field(name, metatype, type_name="", sub_type=None):
    """Construct a QgsField in a QGIS-version-compatible way.

    QGIS >= 3.38 accepts a QMetaType.Type argument; older builds (e.g. QGIS
    3.34 on Qt5) only accept the deprecated QVariant.Type overload. QVariant.Type
    and QMetaType.Type share the same integer values for the types used here, so
    converting via int() is safe.
    """
    if Qgis.QGIS_VERSION_INT >= 33800:
        field = QgsField(name, metatype, type_name)
        if sub_type is not None:
            field.setSubType(sub_type)
        return field
    # Resolved through getattr because the attribute only exists on PyQt5 (this
    # branch is Qt5-only) and a literal reference fails the QGIS plugin
    # repository's Qt6 compatibility check.
    qvariant_type = getattr(QVariant, "Type")
    field = QgsField(name, qvariant_type(int(metatype)), type_name)
    if sub_type is not None:
        field.setSubType(qvariant_type(int(sub_type)))
    return field


def map_numeric_type(data_type: str, numeric_scale):
    """Map a Snowflake column type to a QMetaType, honoring numeric scale.

    A ``NUMBER``/``DECIMAL``/``NUMERIC`` column declared with scale 0 is an
    integer (including primary keys); mapping it to ``Double`` makes QGIS show
    values like ``1.0`` and breaks integer joins. Anything with a fractional
    scale (or an unknown scale) falls back to the type table.

    Unknown types — including Snowflake UDTs reported as
    ``DB.SCHEMA.TYPE_NAME`` — map to ``QString`` so layer load does not crash.
    """
    if data_type in ("NUMBER", "DECIMAL", "NUMERIC") and str(numeric_scale) in (
        "0",
        "0.0",
    ):
        return QMetaType.Type.LongLong
    return mapping_snowflake_qgis_type.get(data_type, QMetaType.Type.QString)


mapping_single_to_multi_geometry_type = {
    "Point": "MultiPoint",
    "LineString": "MultiLineString",
    "Polygon": "MultiPolygon",
}

mapping_multi_single_to_geometry_type = {
    "MultiPoint": "Point",
    "MultiLineString": "LineString",
    "MultiPolygon": "Polygon",
}

# ST_DIMENSION of each single/multi geometry family (0=points, 1=lines,
# 2=polygons). Used instead of parsing every geometry as GeoJSON to filter a
# mixed GEOGRAPHY/GEOMETRY column down to one layer type.
mapping_geometry_type_to_dimension = {
    "Point": 0,
    "MultiPoint": 0,
    "LineString": 1,
    "MultiLineString": 1,
    "Polygon": 2,
    "MultiPolygon": 2,
}

mapping_snowflake_qgis_geometry = {
    "LineString": QgsWkbTypes.Type.LineString,
    "MultiLineString": QgsWkbTypes.Type.MultiLineString,
    "MultiPoint": QgsWkbTypes.Type.MultiPoint,
    "MultiPolygon": QgsWkbTypes.Type.MultiPolygon,
    "Point": QgsWkbTypes.Type.Point,
    "Polygon": QgsWkbTypes.Type.Polygon,
}

mapping_snowflake_qgis_type = {
    "BIGINT": QMetaType.Type.Int,
    "BOOLEAN": QMetaType.Type.Bool,
    "DATE": QMetaType.Type.QDate,
    "TIME": QMetaType.Type.QTime,
    "DOUBLE": QMetaType.Type.Double,
    "FLOAT": QMetaType.Type.Double,
    "INTEGER": QMetaType.Type.Int,
    "TIMESTAMP": QMetaType.Type.QDateTime,
    "VARCHAR": QMetaType.Type.QString,
    # Type used for custom sql when table is not created
    # Not difference betwenn float and integer so all the numeric field are NUMBER
    "NUMBER": QMetaType.Type.Double,
    "STRING": QMetaType.Type.QString,
    "Date": QMetaType.Type.QDate,
    "BOOL": QMetaType.Type.Bool,
    "JSON": QMetaType.Type.QString,
    "TEXT": QMetaType.Type.QString,
    "ARRAY": QMetaType.Type.QVariantList,
    "BINARY": QMetaType.Type.QByteArray,
    "GEOGRAPHY": QMetaType.Type.QString,
    "GEOMETRY": QMetaType.Type.QString,
    "OBJECT": QMetaType.Type.QString,
    "TIMESTAMP_LTZ": QMetaType.Type.QDateTime,
    "TIMESTAMP_NTZ": QMetaType.Type.QDateTime,
    "TIMESTAMP_TZ": QMetaType.Type.QDateTime,
    "VARIANT": QMetaType.Type.QString,
}


SNOWFLAKE_METADATA_TYPE_CODE_DICT = {
    SnowflakeMetadataType.FIXED.value: {
        "name": SnowflakeMetadataType.FIXED.name,
        "qvariant_type": QMetaType.Type.Double,
    },  # NUMBER/INT
    SnowflakeMetadataType.REAL.value: {
        "name": SnowflakeMetadataType.REAL.name,
        "qvariant_type": QMetaType.Type.Double,
    },  # REAL
    SnowflakeMetadataType.TEXT.value: {
        "name": SnowflakeMetadataType.TEXT.name,
        "qvariant_type": QMetaType.Type.QString,
    },  # VARCHAR/STRING
    SnowflakeMetadataType.DATE.value: {
        "name": SnowflakeMetadataType.DATE.name,
        "qvariant_type": QMetaType.Type.QDate,
    },  # DATE
    SnowflakeMetadataType.TIMESTAMP.value: {
        "name": SnowflakeMetadataType.TIMESTAMP.name,
        "qvariant_type": QMetaType.Type.QDateTime,
    },  # TIMESTAMP
    SnowflakeMetadataType.VARIANT.value: {
        "name": SnowflakeMetadataType.VARIANT.name,
        "qvariant_type": QMetaType.Type.QString,
    },  # VARIANT
    SnowflakeMetadataType.TIMESTAMP_LTZ.value: {
        "name": SnowflakeMetadataType.TIMESTAMP_LTZ.name,
        "qvariant_type": QMetaType.Type.QDateTime,
    },  # TIMESTAMP_LTZ
    SnowflakeMetadataType.TIMESTAMP_TZ.value: {
        "name": SnowflakeMetadataType.TIMESTAMP_TZ.name,
        "qvariant_type": QMetaType.Type.QDateTime,
    },  # TIMESTAMP_TZ
    SnowflakeMetadataType.TIMESTAMP_NTZ.value: {
        "name": SnowflakeMetadataType.TIMESTAMP_NTZ.name,
        "qvariant_type": QMetaType.Type.QDateTime,
    },  # TIMESTAMP_NTZ
    SnowflakeMetadataType.OBJECT.value: {
        "name": SnowflakeMetadataType.OBJECT.name,
        "qvariant_type": QMetaType.Type.QString,
    },  # OBJECT
    SnowflakeMetadataType.ARRAY.value: {
        "name": SnowflakeMetadataType.ARRAY.name,
        "qvariant_type": QMetaType.Type.QString,
    },  # ARRAY
    SnowflakeMetadataType.BINARY.value: {
        "name": SnowflakeMetadataType.BINARY.name,
        "qvariant_type": QMetaType.Type.QBitArray,
    },  # BINARY
    SnowflakeMetadataType.TIME.value: {
        "name": SnowflakeMetadataType.TIME.name,
        "qvariant_type": QMetaType.Type.QTime,
    },  # TIME
    SnowflakeMetadataType.BOOLEAN.value: {
        "name": SnowflakeMetadataType.BOOLEAN.name,
        "qvariant_type": QMetaType.Type.Bool,
    },  # BOOLEAN
    SnowflakeMetadataType.GEOGRAPHY.value: {
        "name": SnowflakeMetadataType.GEOGRAPHY.name,
        "qvariant_type": QMetaType.Type.QString,
    },  # GEOGRAPHY
    SnowflakeMetadataType.GEOMETRY.value: {
        "name": SnowflakeMetadataType.GEOMETRY.name,
        "qvariant_type": QMetaType.Type.QString,
    },  # GEOMETRY
    SnowflakeMetadataType.VECTOR.value: {
        "name": SnowflakeMetadataType.VECTOR.name,
        "qvariant_type": QMetaType.Type.QVector2D,
    },  # VECTOR
}
