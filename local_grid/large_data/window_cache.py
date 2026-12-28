"""Local GeoPackage cache for one fetched window (QGIS side, no Snowflake calls)."""

from __future__ import annotations

import decimal
import os
import typing

from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDate, QDateTime, QMetaType, QTime

from ...helpers.mappings import create_qgs_field
from ...helpers.utils import get_qsettings
from ...sf_temporal_support import apply_temporal_field
from ..crs_resolver import resolve_srid_crs
from .window import (
    DEFAULT_CACHE_MAX_AGE_DAYS,
    DEFAULT_CACHE_MAX_BYTES,
    select_cache_evictions,
)

WKB_COLUMN = "__SF_WKB"
_GEOMETRY_CODES = (14, 15)  # GEOGRAPHY, GEOMETRY cursor type codes

# (column name, cursor type code, scale, type meta from SNOWFLAKE_METADATA_TYPE_CODE_DICT)
Column = typing.Tuple[str, int, typing.Any, dict]


def cache_directory() -> str:
    path = os.path.join(QgsApplication.qgisSettingsDirPath(), "snowflake_window_cache")
    os.makedirs(path, exist_ok=True)
    return path


def cache_limits() -> typing.Tuple[int, float]:
    """``(max_bytes, max_age_days)`` from plugin settings."""
    settings = get_qsettings()
    settings.beginGroup("Snowflake/window_cache")
    try:
        # ``type=int`` is a 32-bit conversion and wraps the 2 GiB default to a
        # negative number, so read it as a float.
        max_bytes = int(
            settings.value("max_bytes", DEFAULT_CACHE_MAX_BYTES, type=float)
            or DEFAULT_CACHE_MAX_BYTES
        )
        max_age = float(
            settings.value("max_age_days", DEFAULT_CACHE_MAX_AGE_DAYS, type=float)
            or DEFAULT_CACHE_MAX_AGE_DAYS
        )
    finally:
        settings.endGroup()
    return max_bytes, max_age


def list_cache_file_stats(directory: typing.Optional[str] = None) -> typing.List[dict]:
    directory = directory or cache_directory()
    entries = []
    if not os.path.isdir(directory):
        return entries
    for name in os.listdir(directory):
        if not name.endswith(".gpkg"):
            continue
        path = os.path.join(directory, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        entries.append({"path": path, "size": st.st_size, "mtime": st.st_mtime})
    return entries


def evict_old_cache_files(directory: typing.Optional[str] = None) -> typing.List[str]:
    """Delete aged / oversized cache files. Returns removed paths."""
    directory = directory or cache_directory()
    max_bytes, max_age = cache_limits()
    victims = select_cache_evictions(
        list_cache_file_stats(directory),
        max_bytes=max_bytes,
        max_age_days=max_age,
    )
    removed = []
    for path in victims:
        try:
            os.remove(path)
            removed.append(path)
            # sidecars written by GDAL
            for extra in (path + "-wal", path + "-shm", path + ".aux.xml"):
                if os.path.exists(extra):
                    os.remove(extra)
        except OSError:
            pass
    return removed


_TEMPORAL_WRAPPERS = {
    QMetaType.Type.QDate: QDate,
    QMetaType.Type.QTime: QTime,
    QMetaType.Type.QDateTime: QDateTime,
}


def _convert(value: typing.Any, qtype: typing.Any) -> typing.Any:
    if value is None:
        return None
    if isinstance(value, decimal.Decimal):
        return float(value) if qtype == QMetaType.Type.Double else int(value)
    if qtype == QMetaType.Type.Double:
        return float(value)
    wrap = _TEMPORAL_WRAPPERS.get(qtype)
    return wrap(value) if wrap else value


def build_memory_layer(
    connection_name: str,
    name: str,
    geometry_type: str,
    srid: typing.Any,
    columns: typing.Sequence[Column],
    rows: typing.Sequence[typing.Sequence[typing.Any]],
) -> QgsVectorLayer:
    """Rows from ``cache_select_sql`` (attributes plus WKB) as a memory layer."""
    layer = QgsVectorLayer(f"{geometry_type}?", name, "memory")
    crs = resolve_srid_crs(connection_name, srid)
    if crs.isValid():
        layer.setCrs(crs)
    keep = []
    fields = []
    for idx, (col_name, code, scale, meta) in enumerate(columns):
        if col_name == WKB_COLUMN or code in _GEOMETRY_CODES:
            continue
        qtype = meta.get("qvariant_type", QMetaType.Type.QString)
        if meta.get("name") == "FIXED" and str(scale) in ("0", "0.0"):
            qtype = QMetaType.Type.LongLong
        keep.append((idx, qtype))
        fields.append(create_qgs_field(col_name, qtype, type_name=meta.get("name", "")))
    layer.dataProvider().addAttributes(fields)
    layer.updateFields()
    wkb_idx = next(i for i, c in enumerate(columns) if c[0] == WKB_COLUMN)
    features = []
    for row in rows:
        geometry = QgsGeometry()
        geometry.fromWkb(row[wkb_idx])
        feature = QgsFeature(layer.fields())
        feature.setGeometry(geometry)
        feature.setAttributes([_convert(row[i], q) for i, q in keep])
        features.append(feature)
    layer.dataProvider().addFeatures(features)
    return layer


def write_geopackage(layer: QgsVectorLayer, path: str, name: str) -> None:
    """Write ``layer`` to ``path`` with a spatial index (replaces any old file)."""
    evict_old_cache_files(os.path.dirname(path) or cache_directory())
    if os.path.exists(path):
        os.remove(path)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = name
    options.layerOptions = ["SPATIAL_INDEX=YES"]
    result = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer, path, QgsProject.instance().transformContext(), options
    )
    if result[0] != QgsVectorFileWriter.WriterError.NoError:
        raise RuntimeError(f"GeoPackage write failed: {result[1]}")


def open_cached_layer(
    connection_name: str,
    path: str,
    name: str,
    label: str,
    srid: typing.Any,
    window: typing.Dict[str, typing.Any],
) -> QgsVectorLayer:
    """Open the cached GeoPackage layer and enable the Temporal Controller on it."""
    layer = QgsVectorLayer(f"{path}|layername={name}", label, "ogr")
    if not layer.isValid():
        raise RuntimeError(f"Could not open cached layer {path}")
    crs = resolve_srid_crs(connection_name, srid)
    if crs.isValid() and not layer.crs().isValid():
        layer.setCrs(crs)
    apply_temporal_field(
        layer, window["time_column"], window.get("start"), window.get("end")
    )
    return layer
