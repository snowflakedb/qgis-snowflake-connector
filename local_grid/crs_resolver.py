"""Map Snowflake GEOMETRY SRIDs to QGIS CRSs, including local mine grids.

Snowflake has no ``spatial_ref_sys`` catalog and a GEOMETRY SRID is a free
integer (default 0), so mine-grid data cannot be resolved from the database.
Each connection can instead carry a ``mine_grids`` mapping
``{srid: {name, wkt, unit}}`` whose WKT is an engineering CRS (``ENGCRS``).

Resolution order (a mapping wins because custom SRIDs can collide with real
EPSG codes): mapping, then ``EPSG:<srid>``, then an invalid CRS.

Pure helpers (templates, parsing, hint text) do not import QGIS so they can
be unit-tested without a QGIS runtime.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional, Tuple

SETTINGS_KEY = "mine_grids"
ENABLED_SETTINGS_KEY = "local_grid/enabled"

# key -> (label shown in WKT / UI, metres per unit)
GRID_UNITS: Dict[str, Tuple[str, str]] = {
    "ft": ("foot", "0.3048"),
    "usft": ("US survey foot", "0.3048006096012192"),
    "m": ("metre", "1"),
}


def build_engcrs_wkt(name: str, unit_key: str = "ft") -> str:
    """Return a 2D engineering-CRS WKT with the given linear unit."""
    if unit_key not in GRID_UNITS:
        raise ValueError(f"Unknown grid unit: {unit_key!r}")
    unit_name, factor = GRID_UNITS[unit_key]
    safe_name = (name or "Mine grid").replace('"', "'").strip() or "Mine grid"
    unit = f'LENGTHUNIT["{unit_name}",{factor}]'
    return (
        f'ENGCRS["{safe_name}",EDATUM["Local mine grid"],CS[Cartesian,2],'
        f'AXIS["easting (X)",east,ORDER[1],{unit}],'
        f'AXIS["northing (Y)",north,ORDER[2],{unit}]]'
    )


def parse_mine_grids(raw: Any) -> Dict[int, Dict[str, str]]:
    """Parse the stored JSON; malformed input yields an empty mapping."""
    if not raw:
        return {}
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    grids: Dict[int, Dict[str, str]] = {}
    for key, entry in data.items():
        try:
            srid = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(entry, dict) or not entry.get("wkt"):
            continue
        grids[srid] = {
            "name": str(entry.get("name") or f"SRID {srid}"),
            "wkt": str(entry["wkt"]),
            "unit": str(entry.get("unit") or ""),
        }
    return grids


def serialize_mine_grids(grids: Dict[int, Dict[str, str]]) -> str:
    return json.dumps({str(srid): entry for srid, entry in grids.items()})


def _srid_to_int(srid: Any) -> Optional[int]:
    try:
        return int(srid)
    except (TypeError, ValueError):
        return None


def format_grid_hint(grids: Dict[int, Dict[str, str]]) -> str:
    """Prompt text telling Cortex that GEOMETRY data is a planar local grid."""
    if not grids:
        return ""
    lines = [
        "Local mine grid (Cartesian, NOT lon/lat):",
    ]
    for srid in sorted(grids):
        entry = grids[srid]
        unit = entry.get("unit") or "map units"
        lines.append(f"- GEOMETRY SRID {srid} = {entry['name']} (unit: {unit})")
    lines.append(
        "- Use planar GEOMETRY functions only (ST_DISTANCE, ST_DWITHIN, "
        "ST_INTERSECTS, ST_BUFFER); distances are in the grid unit."
    )
    lines.append(
        "- Never use ST_TRANSFORM, TO_GEOGRAPHY, or lon/lat coordinates "
        "on these columns."
    )
    return "\n".join(lines)


# --- QSettings access -------------------------------------------------------


def _connection_group(connection_name: str) -> str:
    return f"connections/{connection_name}"


def get_mine_grids(connection_name: str) -> Dict[int, Dict[str, str]]:
    if not connection_name:
        return {}
    from ..helpers.utils import get_qsettings

    settings = get_qsettings()
    settings.beginGroup(_connection_group(connection_name))
    try:
        raw = settings.value(SETTINGS_KEY, defaultValue="")
    finally:
        settings.endGroup()
    return parse_mine_grids(raw)


def set_mine_grids(
    connection_name: str, grids: Dict[int, Dict[str, str]]
) -> None:
    from ..helpers.utils import get_qsettings

    settings = get_qsettings()
    settings.beginGroup(_connection_group(connection_name))
    try:
        if grids:
            settings.setValue(SETTINGS_KEY, serialize_mine_grids(grids))
        else:
            settings.remove(SETTINGS_KEY)
    finally:
        settings.endGroup()
    settings.sync()


def is_enabled() -> bool:
    from ..helpers.utils import get_qsettings

    value = get_qsettings().value(ENABLED_SETTINGS_KEY, defaultValue=False)
    return str(value).lower() in ("true", "1")


def set_enabled(enabled: bool) -> None:
    from ..helpers.utils import get_qsettings

    settings = get_qsettings()
    settings.setValue(ENABLED_SETTINGS_KEY, bool(enabled))
    settings.sync()


# --- CRS resolution ---------------------------------------------------------


def is_engineering_crs(crs) -> bool:
    """True for a valid engineering (local Cartesian) CRS."""
    try:
        from qgis.core import Qgis

        return bool(crs.isValid()) and crs.type() == Qgis.CrsType.Engineering
    except Exception:
        return False


def validate_mine_grid_wkt(wkt: str) -> Tuple[Optional[str], str]:
    """Return ``(error, unit_label)``; ``error`` is None when WKT is usable."""
    from qgis.core import QgsCoordinateReferenceSystem, QgsUnitTypes

    crs = QgsCoordinateReferenceSystem.fromWkt(wkt)
    if not crs.isValid():
        return "The WKT is not a valid coordinate reference system.", ""
    if not is_engineering_crs(crs):
        return (
            "The WKT must be an engineering CRS (ENGCRS or DERIVEDPROJCRS "
            "of an engineering datum), not a geographic or projected CRS.",
            "",
        )
    return None, QgsUnitTypes.toString(crs.mapUnits())


def resolve_srid_crs(connection_name: Optional[str], srid: Any):
    """Resolve a GEOMETRY SRID to a QGIS CRS (invalid CRS when unknown)."""
    from qgis.core import QgsCoordinateReferenceSystem

    srid_int = _srid_to_int(srid)
    if srid_int is None:
        return QgsCoordinateReferenceSystem()

    entry = get_mine_grids(connection_name or "").get(srid_int)
    if entry:
        crs = QgsCoordinateReferenceSystem.fromWkt(entry["wkt"])
        if crs.isValid():
            return crs

    if srid_int > 0:
        crs = QgsCoordinateReferenceSystem.fromEpsgId(srid_int)
        if not crs.isValid():
            crs = QgsCoordinateReferenceSystem()
            crs.createFromSrid(srid_int)
        return crs
    return QgsCoordinateReferenceSystem()
