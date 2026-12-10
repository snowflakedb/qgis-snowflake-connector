"""Build layer SQL from agent-returned SQL (no QGIS imports).

Agent SQL is re-run in Snowflake to build layers: it must be a read-only
statement, is row-capped, and may get a point geometry from X/Y or lon/lat
columns. Local mine grids are Cartesian (GEOMETRY, SRID usually 0): X/Y pairs
become ``ST_MAKEGEOMPOINT`` points in the mapped SRID, while lon/lat pairs
become WGS84 GEOGRAPHY points that can never line up with SRID-0 layers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

try:
    from ...helpers.sql import sql_statement_is_read_only
except ImportError:  # pragma: no cover - tests import ``local_grid`` top-level
    from helpers.sql import sql_statement_is_read_only

# Agent layers never load more than this many rows (the provider would
# otherwise fall back to random sampling).
AGENT_LAYER_ROW_CAP = 50_000

KIND_XY = "xy"
KIND_LONLAT = "lonlat"

XY_GEOM_COLUMN = "MINE_GRID_POINT"
LONLAT_GEOM_COLUMN = "WGS84_POINT"

_NUMERIC_TYPES = (
    "NUMBER", "FIXED", "REAL", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "INT",
)
_GEOMETRY_TYPES = ("GEOMETRY", "GEOGRAPHY")

_XY_PAIRS = (
    ("X", "Y"),
    ("EASTING", "NORTHING"),
    ("EAST", "NORTH"),
    ("X_COORD", "Y_COORD"),
    ("X_COORDINATE", "Y_COORDINATE"),
    ("POINT_X", "POINT_Y"),
)
_LONLAT_PAIRS = (
    ("LON", "LAT"),
    ("LONG", "LAT"),
    ("LNG", "LAT"),
    ("LONGITUDE", "LATITUDE"),
)


@dataclass(frozen=True)
class CoordinateColumns:
    kind: str  # KIND_XY or KIND_LONLAT
    x: str  # X / longitude column
    y: str  # Y / latitude column


def _is_numeric(type_name: str) -> bool:
    upper = (type_name or "").upper()
    return any(token in upper for token in _NUMERIC_TYPES)


def geometry_column(columns: Sequence[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """First native GEOMETRY/GEOGRAPHY column, if any."""
    for col in columns:
        if (col.get("type") or "").upper() in _GEOMETRY_TYPES:
            return col
    return None


def detect_coordinate_columns(
    columns: Sequence[Dict[str, str]],
) -> List[CoordinateColumns]:
    """Numeric X/Y-style and lon/lat-style column pairs (X/Y listed first)."""
    numeric = {
        col["name"].upper(): col["name"]
        for col in columns
        if col.get("name") and _is_numeric(col.get("type", ""))
    }
    found: List[CoordinateColumns] = []

    def add(kind: str, x_key: str, y_key: str) -> None:
        if x_key in numeric and y_key in numeric:
            pair = CoordinateColumns(kind, numeric[x_key], numeric[y_key])
            if pair not in found:
                found.append(pair)

    for x_key, y_key in _XY_PAIRS:
        add(KIND_XY, x_key, y_key)
    for key in sorted(numeric):
        if key.endswith("_X"):
            add(KIND_XY, key, key[:-2] + "_Y")
    for x_key, y_key in _LONLAT_PAIRS:
        add(KIND_LONLAT, x_key, y_key)
    return found


def _q(name: str) -> str:
    """Always double-quote: result-set column names are exact."""
    return '"' + name.replace('"', '""') + '"'


def _strip(sql: str) -> str:
    stripped = (sql or "").strip()
    while stripped.endswith(";"):
        stripped = stripped[:-1].rstrip()
    return stripped


def _unique_name(base: str, columns: Sequence[Dict[str, str]]) -> str:
    taken = {c["name"].upper() for c in columns if c.get("name")}
    name, n = base, 2
    while name.upper() in taken:
        name = f"{base}_{n}"
        n += 1
    return name


def wrap_row_cap(sql: str, cap: int = AGENT_LAYER_ROW_CAP) -> str:
    return f"SELECT * FROM ({_strip(sql)}) LIMIT {int(cap)}"  # nosec B608 - sql is validated read-only by the caller; cap is an int


@dataclass(frozen=True)
class LayerSql:
    sql: str
    geom_column: str
    geo_column_type: str  # "GEOMETRY" or "GEOGRAPHY"
    note: str = ""


class LayerSqlError(ValueError):
    pass


def prepare_layer_sql(
    sql: str,
    columns: Sequence[Dict[str, str]],
    coordinates: Optional[CoordinateColumns] = None,
    srid: int = 0,
    cap: int = AGENT_LAYER_ROW_CAP,
) -> LayerSql:
    """Return the capped SQL, geometry column and its type for a layer.

    A native geometry column wins; otherwise ``coordinates`` selects the pair
    to turn into points. Raises :class:`LayerSqlError` when the SQL is not
    read-only or no geometry source exists.
    """
    base = _strip(sql)
    if not sql_statement_is_read_only(base):
        raise LayerSqlError("Only read-only SELECT statements can be added to the map.")

    native = geometry_column(columns)
    if native is not None:
        capped = wrap_row_cap(base, cap)
        geom_type = native["type"].upper()
        return LayerSql(capped, native["name"], geom_type)

    if coordinates is None:
        raise LayerSqlError(
            "The result has no GEOMETRY/GEOGRAPHY column and no X/Y or "
            "lon/lat column pair."
        )
    x, y = _q(coordinates.x), _q(coordinates.y)
    if coordinates.kind == KIND_XY:
        name = _unique_name(XY_GEOM_COLUMN, columns)
        expr = f"ST_SETSRID(ST_MAKEGEOMPOINT(t.{x}, t.{y}), {int(srid)})"
        geom_type = "GEOMETRY"
        note = f"X/Y as mine grid point (SRID {int(srid)})"
    elif coordinates.kind == KIND_LONLAT:
        name = _unique_name(LONLAT_GEOM_COLUMN, columns)
        expr = f"ST_MAKEPOINT(t.{x}, t.{y})"
        geom_type = "GEOGRAPHY"
        note = "lon/lat as WGS84 (does not line up with SRID-0 mine layers)"
    else:
        raise LayerSqlError(f"Unknown coordinate kind: {coordinates.kind!r}")
    wrapped = (
        f"SELECT t.*, {expr} AS {_q(name)} FROM ({base}) t "  # nosec B608 - base validated read-only; identifiers quoted
        f"WHERE t.{x} IS NOT NULL AND t.{y} IS NOT NULL"
    )
    return LayerSql(wrap_row_cap(wrapped, cap), name, geom_type, note)


LONLAT_WARNING = (
    "Lat/lon points are WGS84 and cannot line up with layers in a local "
    "mine grid (SRID 0). Use X/Y as mine grid point for mine data."
)
