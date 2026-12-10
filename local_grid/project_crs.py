"""Keep the project CRS consistent with mine-grid layers.

QGIS passes coordinates through unchanged when transforming between an
engineering CRS and any other CRS, so a mine-grid layer in an EPSG:3857
project silently plots feet as metres. When a Snowflake layer resolved to an
engineering CRS is added we either adopt that CRS (empty project) or warn.
"""

from __future__ import annotations

from typing import Optional

ACTION_NONE = "none"
ACTION_SET = "set"
ACTION_WARN = "warn"


def decide_action(
    layer_is_engineering: bool, other_layer_count: int, project_crs_matches: bool
) -> str:
    """Pure decision: adopt the layer CRS, warn about a mismatch, or do nothing."""
    if not layer_is_engineering or project_crs_matches:
        return ACTION_NONE
    if other_layer_count == 0:
        return ACTION_SET
    return ACTION_WARN


def _is_snowflake_vector_layer(layer) -> bool:
    from qgis.core import QgsVectorLayer

    if not isinstance(layer, QgsVectorLayer):
        return False
    provider = layer.dataProvider()
    return provider is not None and provider.name() == "snowflakedb"


def handle_layers_added(layers, project, message_bar: Optional[object] = None) -> None:
    """Slot for ``QgsProject.layersAdded``."""
    from qgis.core import Qgis

    from .crs_resolver import is_engineering_crs

    added_ids = {layer.id() for layer in layers}
    for layer in layers:
        if not _is_snowflake_vector_layer(layer):
            continue
        layer_crs = layer.crs()
        other_count = sum(1 for lid in project.mapLayers() if lid not in added_ids)
        action = decide_action(
            is_engineering_crs(layer_crs), other_count, project.crs() == layer_crs
        )
        if action == ACTION_SET and project.fileName():
            # Never rewrite the CRS of a saved project that is being opened.
            action = ACTION_WARN
        if action == ACTION_SET:
            project.setCrs(layer_crs)
            if message_bar is not None:
                message_bar.pushMessage(
                    "Mine grid",
                    f"Project CRS set to {layer_crs.description()} "
                    f"({layer.name()}).",
                    level=Qgis.MessageLevel.Info,
                    duration=6,
                )
        elif action == ACTION_WARN and message_bar is not None:
            message_bar.pushMessage(
                "Mine grid CRS mismatch",
                f"'{layer.name()}' uses the local grid {layer_crs.description()} "
                f"but the project CRS is {project.crs().authid() or project.crs().description()}. "
                "QGIS does not reproject between a local grid and other CRSs, so "
                "layers will not line up. Set the project CRS to the mine grid.",
                level=Qgis.MessageLevel.Warning,
                duration=0,
            )
