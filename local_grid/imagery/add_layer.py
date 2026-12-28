"""Create and add imagery raster layers to the project (QGIS side)."""

from __future__ import annotations

import typing

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsLayerTreeGroup,
    QgsMessageLog,
    QgsProject,
    QgsRasterLayer,
)

from ...sf_temporal_support import apply_raster_temporal_range
from ..crs_resolver import is_engineering_crs, resolve_srid_crs
from ..project_crs import decide_action, ACTION_SET, ACTION_WARN
from .catalog import (
    KIND_ARCGIS,
    KIND_FILE,
    KIND_STAGE,
    ImageryItem,
    arcgis_layer_source,
    file_source_path,
    looks_like_cog_or_has_overviews_hint,
    temporal_range,
)
from .path_resolver import make_stable_uri, resolve_stage_path

IMAGERY_GROUP = "Imagery"


def _log(message: str, level=Qgis.MessageLevel.Info) -> None:
    QgsMessageLog.logMessage(message, "Snowflake Plugin", level)


def resolve_item_crs(item: ImageryItem) -> QgsCoordinateReferenceSystem:
    if item.crs_wkt:
        crs = QgsCoordinateReferenceSystem()
        crs.createFromWkt(item.crs_wkt)
        if crs.isValid():
            return crs
    if item.srid is not None and item.connection_name:
        return resolve_srid_crs(item.connection_name, item.srid)
    return QgsCoordinateReferenceSystem()



def open_raster_layer(item: ImageryItem) -> typing.Tuple[QgsRasterLayer, str]:
    """Build a ``QgsRasterLayer`` for ``item``. Returns ``(layer, overview_hint)``."""
    hint = ""
    if item.kind == KIND_FILE:
        source = file_source_path(item.location)
        hint = looks_like_cog_or_has_overviews_hint(item.location)
        layer = QgsRasterLayer(source, item.label(), "gdal")
    elif item.kind == KIND_ARCGIS:
        source, provider = arcgis_layer_source(item.location, str((item.extra or {}).get("service") or ""))
        layer = QgsRasterLayer(source, item.label(), provider)
    elif item.kind == KIND_STAGE:
        source = resolve_stage_path(item)
        if not source:
            raise RuntimeError(
                "Could not obtain a presigned URL for this stage imagery item."
            )
        layer = QgsRasterLayer(source, item.label(), "gdal")
    else:
        raise ValueError(f"Unknown imagery kind: {item.kind}")

    if not layer.isValid():
        raise RuntimeError(
            f"Could not open imagery '{item.label()}': {layer.error().message()}"
        )

    crs = resolve_item_crs(item)
    if crs.isValid():
        layer.setCrs(crs)

    # Stable URI for project save/reload (no secrets / short-lived URLs).
    layer.setCustomProperty(
        "snowflake_imagery_uri",
        make_stable_uri(item.connection_name, item.id),
    )
    layer.setCustomProperty("snowflake_imagery_id", item.id)
    layer.setCustomProperty("snowflake_imagery_connection", item.connection_name)

    start, end = temporal_range(item.acquisition_date)
    apply_raster_temporal_range(layer, start, end)
    return layer, hint


def ensure_imagery_group(project: QgsProject = None) -> QgsLayerTreeGroup:
    project = project or QgsProject.instance()
    root = project.layerTreeRoot()
    group = root.findGroup(IMAGERY_GROUP)
    if group is None:
        group = root.insertGroup(len(root.children()), IMAGERY_GROUP)
    return group


def warn_crs_mismatch(layer: QgsRasterLayer, message_bar=None) -> None:
    project = QgsProject.instance()
    layer_crs = layer.crs()
    if not is_engineering_crs(project.crs()) and not is_engineering_crs(layer_crs):
        return
    other = sum(1 for _ in project.mapLayers())
    # other includes this layer already if added; decide_action expects count before add
    action = decide_action(
        is_engineering_crs(layer_crs) or is_engineering_crs(project.crs()),
        max(0, other - 1),
        project.crs() == layer_crs,
    )
    if action == ACTION_WARN and message_bar is not None:
        message_bar.pushMessage(
            "Mine grid CRS mismatch",
            f"Imagery '{layer.name()}' CRS ({layer_crs.description() or 'unknown'}) "
            f"does not match the project CRS "
            f"({project.crs().authid() or project.crs().description()}). "
            "QGIS does not reproject between a local grid and other CRSs.",
            level=Qgis.MessageLevel.Warning,
            duration=0,
        )
    elif action == ACTION_SET and is_engineering_crs(layer_crs) and not project.fileName():
        project.setCrs(layer_crs)


def add_imagery_item(
    item: ImageryItem,
    message_bar=None,
    to_group: bool = True,
) -> QgsRasterLayer:
    """Open ``item``, add it under the Imagery group (bottom), return the layer."""
    layer, hint = open_raster_layer(item)
    project = QgsProject.instance()
    if to_group:
        group = ensure_imagery_group(project)
        project.addMapLayer(layer, False)
        group.addLayer(layer)
    else:
        project.addMapLayer(layer)
    warn_crs_mismatch(layer, message_bar)
    if hint and message_bar is not None:
        message_bar.pushMessage(
            "Imagery overviews",
            hint,
            level=Qgis.MessageLevel.Info,
            duration=10,
        )
    elif hint:
        _log(hint, Qgis.MessageLevel.Info)
    return layer


def crs_compatible_with_mine_grid(
    service_authid: str, project_is_engineering: bool
) -> typing.Optional[str]:
    """Return a warning string when an ArcGIS service CRS will not line up."""
    if not project_is_engineering:
        return None
    auth = (service_authid or "").upper()
    if not auth or auth.startswith("ENGCRS") or "ENGINEERING" in auth:
        return None
    if auth.startswith("EPSG:"):
        return (
            f"The imagery service reports {service_authid}. The project uses a "
            "local mine grid; QGIS will not reproject between them, so the "
            "image will not line up with SRID-0 layers unless the service is "
            "published in the mine grid."
        )
    return None
