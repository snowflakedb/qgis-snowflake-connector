"""Shared spatial predicate builders for dialog and Processing algorithms.

Predicates operate as ``PRED(table_column, filter_geometry)`` (and distance for
``ST_DWITHIN``), matching the left/right argument order used by the
server-side spatial join algorithm.
"""

from __future__ import annotations

from typing import Optional, Sequence

PREDICATES: Sequence[str] = (
    "ST_INTERSECTS",
    "ST_CONTAINS",
    "ST_WITHIN",
    "ST_DWITHIN",
)

# Human-readable labels for dialog / Processing UI. Index matches PREDICATES.
PREDICATE_LABELS: Sequence[str] = (
    "Intersects",
    "Table feature contains filter",
    "Table feature is within filter",
    "Within distance of filter",
)


def _filter_expression(literal: str, geo_column_type: str, srid) -> str:
    """Build the filter-geometry SQL expression from a WKT literal."""
    column_type = (geo_column_type or "GEOGRAPHY").upper()
    if column_type == "GEOMETRY":
        try:
            srid_int = int(srid) if srid else 0
        except (TypeError, ValueError):
            srid_int = 0
        if srid_int:
            return f"ST_GEOMETRYFROMWKT({literal}, {srid_int})"
        return f"ST_GEOMETRYFROMWKT({literal})"
    return f"TO_GEOGRAPHY({literal})"


def _left_expression(quoted_geom: str, geo_column_type: str) -> str:
    """Build the table-side geometry expression (unwrap H3 when needed)."""
    column_type = (geo_column_type or "GEOGRAPHY").upper()
    if column_type in ("NUMBER", "TEXT"):
        return f"H3_CELL_TO_BOUNDARY({quoted_geom})"
    return quoted_geom


def _normalize_predicate(
    predicate: str,
    distance: Optional[float],
) -> tuple:
    """Return ``(pred_name, distance_or_none)`` or raise ``ValueError``."""
    pred = (predicate or "ST_INTERSECTS").upper()
    if pred not in PREDICATES:
        raise ValueError(
            f"Unknown spatial predicate {predicate!r}. "
            f"Choose one of: {', '.join(PREDICATES)}."
        )
    if pred != "ST_DWITHIN":
        return pred, None
    if distance is None:
        raise ValueError("ST_DWITHIN requires a Distance value.")
    try:
        dist = float(distance)
    except (TypeError, ValueError) as exc:
        raise ValueError("ST_DWITHIN distance must be a number.") from exc
    if dist <= 0:
        raise ValueError("ST_DWITHIN requires a Distance greater than zero.")
    return pred, dist


def build_spatial_predicate_from_expr(
    quoted_geom: str,
    filter_expr: str,
    geo_column_type: str,
    predicate: str = "ST_INTERSECTS",
    distance: Optional[float] = None,
) -> str:
    """Return a SQL spatial predicate with a pre-built filter geometry expression.

    ``filter_expr`` is used as-is (for example a temp-table subquery
    ``(SELECT geom FROM ...)``). It must already be a GEOGRAPHY/GEOMETRY
    expression matching the table column family.
    """
    pred, dist = _normalize_predicate(predicate, distance)
    left = _left_expression(quoted_geom, geo_column_type)
    if pred == "ST_DWITHIN":
        return f"ST_DWITHIN({left}, {filter_expr}, {dist})"
    return f"{pred}({left}, {filter_expr})"


def build_spatial_predicate(
    quoted_geom: str,
    literal: str,
    geo_column_type: str,
    srid=None,
    predicate: str = "ST_INTERSECTS",
    distance: Optional[float] = None,
) -> str:
    """Return a SQL spatial predicate comparing a table column to a filter WKT.

    Parameters
    ----------
    quoted_geom:
        Already-quoted identifier for the Snowflake geometry column.
    literal:
        Already-quoted (or preview-elided) WKT string literal.
    geo_column_type:
        ``GEOGRAPHY``, ``GEOMETRY``, ``NUMBER`` or ``TEXT`` (H3).
    srid:
        Column SRID; used only for ``GEOMETRY`` with ``ST_GEOMETRYFROMWKT``.
    predicate:
        One of ``PREDICATES``. Default ``ST_INTERSECTS``.
    distance:
        Required when ``predicate`` is ``ST_DWITHIN``; must be ``> 0``.
        Units are metres for GEOGRAPHY/H3 and the column CRS units for
        GEOMETRY.

    Raises
    ------
    ValueError
        Unknown predicate, or ``ST_DWITHIN`` without a positive distance.
    """
    right = _filter_expression(literal, geo_column_type, srid)
    return build_spatial_predicate_from_expr(
        quoted_geom,
        right,
        geo_column_type,
        predicate=predicate,
        distance=distance,
    )
