"""Create / update the Drill and Blast atlas layout and export one PDF per blast."""

from __future__ import annotations

import os
from typing import Optional, Tuple

from qgis.core import (
    Qgis,
    QgsLayoutExporter,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemScaleBar,
    QgsPrintLayout,
    QgsReadWriteContext,
    QgsScaleBarSettings,
    QgsUnitTypes,
)
from qgis.PyQt.QtXml import QDomDocument

from . import expressions

LAYOUT_NAME = "Drill and Blast atlas"
TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "drill_and_blast_atlas.qpt"
)
IMAGERY_GROUP = "Imagery"

# Item ids used by the template (set when the .qpt is generated).
MAP_ID = "map"
TITLE_ID = "title"
BLAST_ID = "blast_id"
IMAGERY_ID = "imagery_date"
SCALEBAR_ID = "scalebar"
LEGEND_ID = "legend"


def load_template_layout(project, name: str = LAYOUT_NAME):
    """Return a new (not yet registered) layout loaded from the bundled .qpt."""
    with open(TEMPLATE_PATH, encoding="utf-8") as fh:
        doc = QDomDocument()
        if not doc.setContent(fh.read()):
            raise ValueError("The atlas layout template is not valid XML.")
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    _items, ok = layout.loadFromTemplate(doc, QgsReadWriteContext())
    if not ok:
        raise ValueError("Could not load the atlas layout template.")
    layout.setName(name)
    # The template stores a fixed segment size of 0, which draws an empty bar.
    # Fit the width instead, within the room left of the page edge.
    scalebar = layout.itemById(SCALEBAR_ID)
    if isinstance(scalebar, QgsLayoutItemScaleBar):
        scalebar.setSegmentSizeMode(
            QgsScaleBarSettings.SegmentSizeMode.SegmentSizeFitWidth
        )
        scalebar.setMinimumBarWidth(30)
        scalebar.setMaximumBarWidth(60)
    return layout


def imagery_label_text(project) -> str:
    """Names of visible layers in the project's Imagery group."""
    group = project.layerTreeRoot().findGroup(IMAGERY_GROUP)
    if group is None:
        return "Imagery: none"
    names = [
        node.layer().name()
        for node in group.findLayers()
        if node.isVisible() and node.layer() is not None
    ]
    return "Imagery: " + (", ".join(names) if names else "none")


def _item(layout, item_id: str, kind):
    item = layout.itemById(item_id)
    if item is None or not isinstance(item, kind):
        raise ValueError(f"Atlas layout is missing the {item_id!r} item.")
    return item


def configure_layout_items(layout, project) -> None:
    """Scale bar in project units and the imagery label; nothing hard-coded."""
    scalebar = _item(layout, SCALEBAR_ID, QgsLayoutItemScaleBar)
    units = project.crs().mapUnits()
    if units != Qgis.DistanceUnit.Unknown:
        scalebar.setUnits(units)
        scalebar.applyDefaultSize(units)
        scalebar.setUnitLabel(QgsUnitTypes.toAbbreviatedString(units))
    _item(layout, IMAGERY_ID, QgsLayoutItemLabel).setText(imagery_label_text(project))


def setup_atlas(
    layout,
    coverage_layer,
    blast_field: str,
    filter_expression: Optional[str] = None,
) -> None:
    """Point the layout's atlas at ``coverage_layer`` driven by ``blast_field``."""
    if coverage_layer.fields().lookupField(blast_field) < 0:
        raise ValueError(f"Coverage layer has no field {blast_field!r}.")
    atlas = layout.atlas()
    atlas.setEnabled(True)
    atlas.setCoverageLayer(coverage_layer)
    atlas.setPageNameExpression(expressions.page_name_expression(blast_field))
    atlas.setFilenameExpression(expressions.filename_expression(blast_field))
    atlas.setSortFeatures(True)
    atlas.setSortExpression(expressions.sort_expression(blast_field))
    atlas.setSortAscending(True)
    atlas.setHideCoverage(False)
    if filter_expression:
        atlas.setFilterFeatures(True)
        atlas.setFilterExpression(filter_expression)
    else:
        atlas.setFilterFeatures(False)
        atlas.setFilterExpression("")
    map_item = _item(layout, MAP_ID, QgsLayoutItemMap)
    map_item.setAtlasDriven(True)
    map_item.setAtlasScalingMode(QgsLayoutItemMap.AtlasScalingMode.Auto)
    map_item.setAtlasMargin(0.1)
    legend = layout.itemById(LEGEND_ID)
    if isinstance(legend, QgsLayoutItemLegend):
        legend.setLinkedMap(map_item)


def ensure_atlas_layout(
    project,
    coverage_layer,
    blast_field: str,
    filter_expression: Optional[str] = None,
    name: str = LAYOUT_NAME,
):
    """Create the atlas layout in ``project`` or update the existing one."""
    manager = project.layoutManager()
    layout = manager.layoutByName(name)
    if layout is None:
        layout = load_template_layout(project, name)
        manager.addLayout(layout)
    configure_layout_items(layout, project)
    setup_atlas(layout, coverage_layer, blast_field, filter_expression)
    return layout


def export_blast_pdfs(layout, folder: str) -> Tuple[int, str]:
    """Export one PDF per atlas feature into ``folder``.

    Returns ``(file_count, error_message)``; ``error_message`` is empty on
    success. Runs on the calling thread: QGIS layout rendering is not
    thread-safe, so no QgsTask is used.
    """
    atlas = layout.atlas()
    if not atlas.enabled():
        return 0, "The layout atlas is not enabled."
    count = atlas.updateFeatures()
    if count == 0:
        return 0, "The atlas has no features (check the coverage layer and filter)."
    os.makedirs(folder, exist_ok=True)
    exporter_settings = QgsLayoutExporter.PdfExportSettings()
    result, error = QgsLayoutExporter.exportToPdfs(
        atlas, os.path.join(folder, "blast.pdf"), exporter_settings
    )
    if result != QgsLayoutExporter.ExportResult.Success:
        return 0, error or f"Atlas export failed (code {int(result)})."
    return count, ""
