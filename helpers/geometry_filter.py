"""Collect QGIS layer / selection geometry as WKT for Snowflake ST_INTERSECTS.

Used by the spatial-filter dialog to build a server-side geometry predicate
from a project layer or its selected features (issue #136).

Pure helpers (``elide_wkt_for_preview``, ``format_wkt_sql_literal``,
``is_valid_lonlat_extent``) intentionally avoid importing PyQGIS so they can
be unit-tested in CI without a QGIS runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

# Leave headroom under Snowflake's ~1 MB SQL text limit for the rest of the
# SELECT / WHERE / LIMIT statement and for project URI storage.
DEFAULT_MAX_WKT_CHARS = 800_000
DEFAULT_MAX_FEATURES = 50_000
WKT_PRECISION = 6

# Progressive Douglas-Peucker tolerances (in target CRS units). For EPSG:4326
# these are degrees; for projected CRS they are map units.
SIMPLIFY_TOLERANCES: Tuple[float, ...] = (
    1e-6,
    1e-5,
    1e-4,
    1e-3,
    1e-2,
    0.05,
    0.1,
    0.5,
    1.0,
    5.0,
)


class GeometryFilterError(Exception):
    """Raised when a filter geometry cannot be built for the user."""


class GeometryFilterTooLargeError(GeometryFilterError):
    """Raised when the assembled WKT exceeds ``max_wkt_chars``."""

    def __init__(self, message: str, wkt_chars: int):
        super().__init__(message)
        self.wkt_chars = wkt_chars


@dataclass(frozen=True)
class GeometryFilterInfo:
    """Metadata about a collected filter geometry."""

    feature_count: int
    wkt_chars: int
    simplified: bool
    simplify_tolerance: Optional[float] = None
    wkb_type_name: str = ""


def is_valid_lonlat_extent(
    xmin: float, ymin: float, xmax: float, ymax: float
) -> bool:
    """True when the bounding box fits WGS84 lon/lat ranges."""
    return (
        -180.0 <= xmin <= 180.0
        and -180.0 <= xmax <= 180.0
        and -90.0 <= ymin <= 90.0
        and -90.0 <= ymax <= 90.0
    )


def elide_wkt_for_preview(wkt: str, max_show: int = 72) -> str:
    """Shorten a WKT value for display (type prefix + ellipsis only)."""
    if not wkt:
        return ""
    if len(wkt) <= max_show:
        return wkt
    paren = wkt.find("(")
    prefix = wkt[:paren] if paren > 0 else wkt[:16]
    return f"{prefix}((…))"


def format_wkt_sql_literal(wkt: str, preview: bool = False, max_show: int = 72) -> str:
    """Return a SQL string literal for ``wkt``, optionally elided for preview.

    Preview form keeps the size comment *outside* the quotes, e.g.
    ``'MULTIPOLYGON((…))' /* 123 KB */``.
    """
    from .sql import quote_literal

    if not wkt:
        return quote_literal("")
    if preview and len(wkt) > max_show:
        chars = len(wkt)
        size_label = (
            f"{chars // 1024} KB" if chars >= 1024 else f"{chars} B"
        )
        return f"'{elide_wkt_for_preview(wkt, max_show)}' /* {size_label} */"
    return quote_literal(wkt)


def geometry_as_wkt(geom, precision: int = WKT_PRECISION) -> str:
    """Export ``geom`` as WKT with a stable precision."""
    if geom is None or geom.isEmpty():
        return ""
    # QgsGeometry.asWkt(precision) is available in modern QGIS; fall back
    # without precision when running against older APIs in tests/stubs.
    try:
        return geom.asWkt(precision)
    except TypeError:
        return geom.asWkt()


def simplify_to_fit(
    geom,
    max_wkt_chars: int = DEFAULT_MAX_WKT_CHARS,
    tolerances: Sequence[float] = SIMPLIFY_TOLERANCES,
) -> Tuple[object, Optional[float], str]:
    """Simplify ``geom`` until its WKT fits ``max_wkt_chars``.

    Returns ``(geometry, tolerance_used_or_None, wkt)``. Raises
    ``GeometryFilterTooLargeError`` when no tolerance is enough.
    """
    if geom is None or geom.isEmpty():
        raise GeometryFilterError("Cannot simplify an empty geometry.")

    wkt = geometry_as_wkt(geom)
    if len(wkt) <= max_wkt_chars:
        return geom, None, wkt

    last = geom
    for tol in tolerances:
        simplified = last.simplify(tol)
        if simplified is None or simplified.isEmpty():
            continue
        # Prefer a valid result when the simplify step introduces issues.
        if not simplified.isGeosValid():
            try:
                simplified = simplified.makeValid()
            except Exception:  # nosec B110 - keep last valid candidate
                continue
        if simplified is None or simplified.isEmpty():
            continue
        wkt = geometry_as_wkt(simplified)
        if len(wkt) <= max_wkt_chars:
            return simplified, float(tol), wkt
        last = simplified

    raise GeometryFilterTooLargeError(
        f"Filter geometry is still too large after simplification "
        f"({len(wkt):,} characters; limit is {max_wkt_chars:,}). "
        f"Select fewer features or a simpler layer.",
        wkt_chars=len(wkt),
    )


def _target_crs_or_raise(target_crs):
    from qgis.core import QgsCoordinateReferenceSystem

    if target_crs is None:
        raise GeometryFilterError("A target CRS is required for the filter geometry.")
    if isinstance(target_crs, int):
        crs = QgsCoordinateReferenceSystem.fromEpsgId(int(target_crs))
    elif isinstance(target_crs, str):
        crs = QgsCoordinateReferenceSystem(target_crs)
    else:
        crs = target_crs
    if crs is None or not crs.isValid():
        raise GeometryFilterError(
            f"Invalid target CRS for the filter geometry: {target_crs!r}."
        )
    return crs


def _is_engineering_crs(crs) -> bool:
    try:
        from qgis.core import Qgis

        return bool(crs.isValid()) and crs.type() == Qgis.CrsType.Engineering
    except Exception:
        return False


def _iter_source_features(layer, selected_only: bool):
    if selected_only:
        return layer.getSelectedFeatures()
    return layer.getFeatures()


def collect_filter_geometry(
    layer,
    selected_only: bool,
    target_crs,
    *,
    max_features: int = DEFAULT_MAX_FEATURES,
    max_wkt_chars: int = DEFAULT_MAX_WKT_CHARS,
    require_lonlat: bool = False,
    allow_simplify: bool = False,
    local_xy: bool = False,
) -> Tuple[str, GeometryFilterInfo]:
    """Build a single WKT filter geometry from a vector layer.

    Parameters
    ----------
    layer:
        Source vector layer (must be valid and have a geometry type).
    selected_only:
        When True, only selected features are used.
    target_crs:
        Destination CRS (``QgsCoordinateReferenceSystem``, EPSG id, or auth id
        string). For GEOGRAPHY / H3 columns this should be EPSG:4326; for
        GEOMETRY columns it should match the Snowflake column SRID.
    max_features:
        Hard cap to keep the dialog responsive.
    max_wkt_chars:
        Maximum accepted WKT length.
    require_lonlat:
        When True, reject results whose bounding box falls outside WGS84
        lon/lat (GEOGRAPHY / H3 predicates).
    local_xy:
        When True the table column has an unresolved SRID (for example 0, a
        local Cartesian grid): geometry coordinates are used as-is with no
        CRS transform and ``target_crs`` is ignored.
    allow_simplify:
        When True and the WKT is oversized, apply ``simplify_to_fit``.
        When False, raise ``GeometryFilterTooLargeError`` so the UI can ask
        for consent first.

    Returns
    -------
    (wkt, info)
    """
    from qgis.core import (
        QgsCoordinateTransform,
        QgsCsException,
        QgsGeometry,
        QgsProject,
        QgsVectorLayer,
        QgsWkbTypes,
    )

    if layer is None or not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        raise GeometryFilterError("The selected layer is missing or invalid.")

    null_geometry = getattr(
        getattr(QgsWkbTypes, "GeometryType", QgsWkbTypes),
        "NullGeometry",
        getattr(QgsWkbTypes, "NullGeometry", None),
    )
    if null_geometry is not None and layer.geometryType() == null_geometry:
        raise GeometryFilterError(
            "The selected layer has no geometry column."
        )

    if selected_only and layer.selectedFeatureCount() == 0:
        raise GeometryFilterError(
            "No features are selected on the chosen layer."
        )

    source_crs = layer.crs()
    transform = None
    if not local_xy:
        dest_crs = _target_crs_or_raise(target_crs)
        if (
            source_crs is not None
            and source_crs.isValid()
            and source_crs != dest_crs
        ):
            # QGIS passes coordinates through unchanged between an engineering
            # CRS and any other CRS, which would silently mis-place the filter.
            if _is_engineering_crs(dest_crs) != _is_engineering_crs(source_crs):
                raise GeometryFilterError(
                    f"The filter layer CRS ({source_crs.authid() or source_crs.description()}) "
                    f"cannot be converted to the table CRS "
                    f"({dest_crs.authid() or dest_crs.description()}) because one "
                    f"is a local Cartesian grid. Use a layer in the same CRS."
                )
            transform = QgsCoordinateTransform(
                source_crs, dest_crs, QgsProject.instance()
            )

    geoms: List = []
    count = 0
    for feature in _iter_source_features(layer, selected_only):
        geom = feature.geometry()
        if geom is None or geom.isEmpty():
            continue
        count += 1
        if count > max_features:
            raise GeometryFilterError(
                f"Too many features to use as a spatial filter "
                f"(limit is {max_features:,}). "
                f"Select fewer features or use a layer extent instead."
            )
        g = QgsGeometry(geom)
        if transform is not None:
            try:
                g.transform(transform)
            except QgsCsException as exc:
                raise GeometryFilterError(
                    f"Could not transform feature geometry to the target CRS: {exc}"
                ) from exc
        if not g.isGeosValid():
            try:
                g = g.makeValid()
            except Exception:  # nosec B110 - skip irreparable geometries
                continue
        if g is None or g.isEmpty():
            continue
        geoms.append(g)

    if not geoms:
        if selected_only:
            raise GeometryFilterError(
                "The selection has no usable (non-empty) geometries."
            )
        raise GeometryFilterError(
            "The selected layer has no usable (non-empty) geometries."
        )

    if len(geoms) == 1:
        combined = geoms[0]
    else:
        combined = QgsGeometry.unaryUnion(geoms)
        if combined is None or combined.isEmpty():
            # Fallback when unaryUnion fails (e.g. mixed types): collect.
            combined = QgsGeometry.collectGeometry(geoms)
        if combined is not None and not combined.isEmpty() and not combined.isGeosValid():
            try:
                combined = combined.makeValid()
            except Exception:  # nosec B110 - keep combined as-is for WKT export
                pass

    if combined is None or combined.isEmpty():
        raise GeometryFilterError(
            "Could not combine the selected geometries into a filter shape."
        )

    if require_lonlat:
        bbox = combined.boundingBox()
        if bbox is None or not is_valid_lonlat_extent(
            bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum()
        ):
            raise GeometryFilterError(
                "Filter geometry is outside the valid WGS84 longitude/latitude "
                "range after CRS transform. Check the layer CRS."
            )

    wkt = geometry_as_wkt(combined)
    simplified = False
    tolerance_used: Optional[float] = None

    if len(wkt) > max_wkt_chars:
        if not allow_simplify:
            raise GeometryFilterTooLargeError(
                f"Filter geometry WKT is too large ({len(wkt):,} characters; "
                f"limit is {max_wkt_chars:,}). "
                f"You can simplify the geometry (boundaries become approximate) "
                f"or select fewer / simpler features.",
                wkt_chars=len(wkt),
            )
        combined, tolerance_used, wkt = simplify_to_fit(
            combined, max_wkt_chars=max_wkt_chars
        )
        simplified = tolerance_used is not None

    type_name = ""
    try:
        type_name = QgsWkbTypes.displayString(combined.wkbType())
    except Exception:  # nosec B110 - display name is informational only
        type_name = ""

    info = GeometryFilterInfo(
        feature_count=count,
        wkt_chars=len(wkt),
        simplified=simplified,
        simplify_tolerance=tolerance_used,
        wkb_type_name=type_name,
    )
    return wkt, info
