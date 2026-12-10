"""Apply a bundled mine-map QML style to a QGIS vector layer."""

from __future__ import annotations

from typing import Optional

from qgis.core import Qgis

from ..agent.style_apply import apply_style_spec
from . import registry

_GEOMETRY_NAMES = {
    Qgis.GeometryType.Point: "point",
    Qgis.GeometryType.Line: "line",
    Qgis.GeometryType.Polygon: "polygon",
}


def apply_bundled_style(
    layer,
    style_id: str,
    field: Optional[str] = None,
    tolerance: Optional[float] = None,
) -> None:
    """Load the bundled QML for ``style_id`` onto ``layer``.

    The QML is used as-is when the layer has the style's default field and the
    default tolerance. A different field or tolerance rewrites the renderer
    through the validated ``style_spec`` path (no hand-edited XML, no free-form
    styling). Raises ``ValueError`` for unknown styles, missing fields or a
    geometry type the style does not support.
    """
    meta = registry.get_style(style_id)
    field_name, tol = registry.resolve_overrides(style_id, field, tolerance)

    geometry = _GEOMETRY_NAMES.get(layer.geometryType())
    if geometry not in meta["geometry"]:
        raise ValueError(
            f"Style {style_id!r} supports {', '.join(meta['geometry'])} layers, "
            f"not {geometry or 'this geometry type'}."
        )
    if layer.fields().lookupField(field_name) < 0:
        raise ValueError(f"Layer has no field {field_name!r}.")

    message, ok = layer.loadNamedStyle(registry.qml_path(style_id))
    if not ok:
        raise ValueError(f"Could not load style {style_id!r}: {message}")

    kind = meta["kind"]
    if kind == registry.KIND_DIVERGING:
        if field_name != meta["field"] or tol != float(meta["default_tolerance"]):
            apply_style_spec(
                layer,
                {
                    "mode": "diverging",
                    "field": field_name,
                    "classes": 5,
                    "ramp": meta["ramp"],
                    "center": 0.0,
                    "tolerance": tol,
                },
            )
    elif kind == registry.KIND_CATEGORIZED:
        if field_name != meta["field"]:
            apply_style_spec(layer, {"mode": "categorized", "field": field_name})
    elif field_name != meta["field"]:  # contours: relabel only
        labeling = layer.labeling()
        if labeling is not None:
            settings = labeling.settings()
            settings.fieldName = field_name
            layer.setLabeling(type(labeling)(settings))
    layer.triggerRepaint()
