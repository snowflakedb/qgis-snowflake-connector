"""Apply a validated style dict (see ``style_spec``) to a QGIS vector layer."""

from __future__ import annotations

from typing import Any, Dict

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsClassificationQuantile,
    QgsGradientColorRamp,
    QgsGraduatedSymbolRenderer,
    QgsRendererRange,
    QgsSingleSymbolRenderer,
    QgsStyle,
    QgsSymbol,
)
from qgis.PyQt.QtGui import QColor

from .style_spec import (
    diverging_breaks,
    diverging_breaks_with_tolerance,
    validate_style_spec,
)

_RAMP_NAMES = {
    "viridis": "Viridis",
    "blues": "Blues",
    "greens": "Greens",
    "reds": "Reds",
    "spectral": "Spectral",
    "rdbu": "RdBu",
    "rdylgn": "RdYlGn",
}


def _color_ramp(name: str):
    ramp = QgsStyle.defaultStyle().colorRamp(_RAMP_NAMES.get(name, "Viridis"))
    if ramp is None:
        ramp = QgsGradientColorRamp(QColor("#2c7bb6"), QColor("#d7191c"))
    return ramp


def _base_symbol(layer, color: str):
    symbol = QgsSymbol.defaultSymbol(layer.geometryType())
    symbol.setColor(QColor(color))
    return symbol


def apply_style_spec(layer, spec: Dict[str, Any]) -> None:
    """Validate ``spec`` against the layer's fields and set its renderer."""
    field_names = [f.name() for f in layer.fields()]
    spec = validate_style_spec(spec, field_names)
    symbol = _base_symbol(layer, spec["color"])
    mode = spec["mode"]

    if mode == "single":
        renderer = QgsSingleSymbolRenderer(symbol)
    elif mode == "categorized":
        idx = layer.fields().lookupField(spec["field"])
        values = sorted(
            (v for v in layer.uniqueValues(idx, 50) if v is not None), key=str
        )
        categories = QgsCategorizedSymbolRenderer.createCategories(
            values, symbol, layer, spec["field"]
        )
        renderer = QgsCategorizedSymbolRenderer(spec["field"], categories)
        renderer.updateColorRamp(_color_ramp("spectral"))
    elif mode == "graduated":
        renderer = QgsGraduatedSymbolRenderer(spec["field"], [])
        renderer.setSourceSymbol(symbol)
        renderer.setSourceColorRamp(_color_ramp(spec["ramp"]))
        renderer.setClassificationMethod(QgsClassificationQuantile())
        renderer.updateClasses(layer, spec["classes"])
    else:  # diverging
        renderer = _diverging_renderer(layer, spec, symbol)

    layer.setRenderer(renderer)
    layer.triggerRepaint()


def _diverging_renderer(layer, spec: Dict[str, Any], symbol):
    idx = layer.fields().lookupField(spec["field"])
    vmin, vmax = layer.minimumAndMaximumValue(idx)
    if vmin is None or vmax is None:
        return QgsSingleSymbolRenderer(symbol)
    tolerance = spec.get("tolerance", 0.0)
    if tolerance > 0:
        edges = diverging_breaks_with_tolerance(
            float(vmin), float(vmax), spec["center"], spec["classes"], tolerance
        )
    else:
        edges = diverging_breaks(
            float(vmin), float(vmax), spec["center"], spec["classes"]
        )
    ramp = _color_ramp(spec["ramp"])
    count = len(edges) - 1
    neutral_index = count // 2 if tolerance > 0 else None
    ranges = []
    for i in range(count):
        class_symbol = symbol.clone()
        if i == neutral_index:
            class_symbol.setColor(QColor(spec["neutral_color"]))
        else:
            class_symbol.setColor(ramp.color(i / max(count - 1, 1)))
        label = f"{edges[i]:.4g} to {edges[i + 1]:.4g}"
        ranges.append(
            QgsRendererRange(edges[i], edges[i + 1], class_symbol, label)
        )
    return QgsGraduatedSymbolRenderer(spec["field"], ranges)
