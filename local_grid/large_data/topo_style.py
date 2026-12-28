"""Layer settings for dense topo (contour) lines: scale visibility, simplify, labels."""

from __future__ import annotations

from typing import Any, Dict

from qgis.core import (
    Qgis,
    QgsPalLayerSettings,
    QgsVectorLayerSimpleLabeling,
    QgsVectorSimplifyMethod,
)


def apply_topo_settings(layer, settings: Dict[str, Any]) -> None:
    """Apply sanitized settings from ``window.sanitize_topo_settings``."""
    min_scale = settings.get("min_scale", 0)
    if min_scale:
        # Visible only when zoomed in beyond 1:min_scale.
        layer.setScaleBasedVisibility(True)
        layer.setMinimumScale(float(min_scale))
        layer.setMaximumScale(0.0)

    simplify_px = settings.get("simplify_px", 0.0)
    if simplify_px:
        method = QgsVectorSimplifyMethod()
        method.setSimplifyHints(
            QgsVectorSimplifyMethod.SimplifyHint.GeometrySimplification
        )
        method.setSimplifyAlgorithm(
            QgsVectorSimplifyMethod.SimplifyAlgorithm.Distance
        )
        method.setThreshold(float(simplify_px))
        layer.setSimplifyMethod(method)

    field = settings.get("elevation_column")
    if field and layer.fields().lookupField(field) >= 0:
        labels = QgsPalLayerSettings()
        labels.fieldName = field
        labels.isExpression = False
        labels.placement = Qgis.LabelPlacement.Line
        layer.setLabeling(QgsVectorLayerSimpleLabeling(labels))
        layer.setLabelsEnabled(True)
    layer.triggerRepaint()
