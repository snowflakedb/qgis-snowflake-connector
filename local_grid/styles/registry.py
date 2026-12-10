"""Catalogue of bundled mine-map styles (no QGIS imports).

Each style is a ``<id>.qml`` file plus a ``<id>.json`` metadata sibling in this
folder. The QML is the visual source of truth; the metadata names the default
value field (and tolerance for the diverging style) so the apply helper can
rewrite them without hand-editing XML.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple

STYLES_DIR = os.path.dirname(os.path.abspath(__file__))

KIND_DIVERGING = "diverging"
KIND_CATEGORIZED = "categorized"
KIND_CONTOURS = "contours"
KINDS = (KIND_DIVERGING, KIND_CATEGORIZED, KIND_CONTOURS)
GEOMETRIES = ("point", "line", "polygon")

STYLE_IDS = (
    "over_under_drill",
    "roads_by_class",
    "equipment_by_type",
    "topo_contours",
)


def _meta_path(style_id: str) -> str:
    return os.path.join(STYLES_DIR, f"{style_id}.json")


def qml_path(style_id: str) -> str:
    """Absolute path of the bundled QML for ``style_id`` (must be a known id)."""
    _require_known(style_id)
    return os.path.join(STYLES_DIR, f"{style_id}.qml")


def _require_known(style_id: str) -> None:
    if style_id not in STYLE_IDS:
        raise ValueError(
            f"Unknown mine-map style {style_id!r} (allowed: {', '.join(STYLE_IDS)})."
        )


def get_style(style_id: str) -> Dict[str, Any]:
    """Return the validated metadata dict of a bundled style."""
    _require_known(style_id)
    with open(_meta_path(style_id), encoding="utf-8") as fh:
        meta = json.load(fh)
    if meta.get("id") != style_id:
        raise ValueError(f"Style metadata id mismatch for {style_id!r}.")
    if meta.get("kind") not in KINDS:
        raise ValueError(f"Style {style_id!r} has an unknown kind.")
    if not meta.get("field") or not isinstance(meta["field"], str):
        raise ValueError(f"Style {style_id!r} needs a default 'field'.")
    geometries = meta.get("geometry")
    if not geometries or any(g not in GEOMETRIES for g in geometries):
        raise ValueError(f"Style {style_id!r} has invalid 'geometry'.")
    if meta["kind"] == KIND_DIVERGING:
        tol = meta.get("default_tolerance")
        if not isinstance(tol, (int, float)) or isinstance(tol, bool) or tol < 0:
            raise ValueError(f"Style {style_id!r} needs a 'default_tolerance' >= 0.")
    return meta


def list_styles() -> List[Dict[str, Any]]:
    return [get_style(style_id) for style_id in STYLE_IDS]


def resolve_overrides(
    style_id: str,
    field: Optional[str] = None,
    tolerance: Optional[float] = None,
) -> Tuple[str, Optional[float]]:
    """Return the effective ``(field, tolerance)`` for a style.

    ``tolerance`` is only meaningful for the diverging style and is ``None``
    for every other kind (an explicit tolerance for those is rejected).
    """
    meta = get_style(style_id)
    effective_field = (field or "").strip() or meta["field"]
    if meta["kind"] != KIND_DIVERGING:
        if tolerance is not None:
            raise ValueError(f"Style {style_id!r} does not take a tolerance.")
        return effective_field, None
    if tolerance is None:
        return effective_field, float(meta["default_tolerance"])
    try:
        value = float(tolerance)
    except (TypeError, ValueError):
        raise ValueError("Tolerance must be a number.") from None
    if not math.isfinite(value) or value < 0:
        raise ValueError("Tolerance must be a finite number >= 0.")
    return effective_field, value
