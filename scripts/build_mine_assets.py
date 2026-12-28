#!/usr/bin/env python3
"""Regenerate the bundled mine-map assets (needs PyQGIS; not shipped in the ZIP).

Writes, under ``local_grid/``:
  styles/*.qml                     bundled styles
  layouts/drill_and_blast_atlas.qpt  atlas layout template
  templates/*.qlr, drill_and_blast.qgz  layer definitions + project template

Run with a QGIS Python interpreter from the repository root:
    python scripts/build_mine_assets.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsGraduatedSymbolRenderer,
    QgsLayerDefinition,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemPage,
    QgsLayoutItemScaleBar,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsLineSymbol,
    QgsMapLayer,
    QgsMarkerSymbol,
    QgsPrintLayout,
    QgsProject,
    QgsReadWriteContext,
    QgsRendererCategory,
    QgsRendererRange,
    QgsStyle,
    QgsUnitTypes,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor  # noqa: E402

from local_grid.agent.style_spec import (  # noqa: E402
    DEFAULT_NEUTRAL_COLOR,
    diverging_breaks_with_tolerance,
)
from local_grid.large_data.topo_style import apply_topo_settings  # noqa: E402
from local_grid.layouts import atlas  # noqa: E402
from local_grid.styles import registry  # noqa: E402
from local_grid.templates import catalog  # noqa: E402

STYLE_CATEGORIES = QgsMapLayer.StyleCategory.Symbology | QgsMapLayer.StyleCategory.Labeling

DRILL_URI = (
    "Point?field=BLAST_ID:string&field=HOLE_ID:string"
    "&field=DESIGN_DEPTH:double&field=ACTUAL_DEPTH:double&field=DEVIATION:double"
)
BLAST_URI = "Polygon?field=BLAST_ID:string&field=BLAST_DATE:string"
ROAD_URI = "LineString?field=CLASS:string&field=STATUS:string"
EQUIPMENT_URI = "Point?field=TYPE:string&field=NAME:string"
TOPO_URI = "LineString?field=ELEVATION:double"


def _save_qml(layer, style_id):
    path = registry.qml_path(style_id)
    layer.saveNamedStyle(path, categories=STYLE_CATEGORIES)
    print("wrote", path)


def style_over_under_drill(layer):
    meta = registry.get_style("over_under_drill")
    tol = float(meta["default_tolerance"])
    edges = diverging_breaks_with_tolerance(-5.0, 5.0, 0.0, 5, tol)
    # Open-ended outer classes so any deviation is covered.
    bounds = [-1e6] + edges[1:-1] + [1e6]
    ramp = QgsStyle.defaultStyle().colorRamp("RdBu")
    count = len(bounds) - 1
    ranges = []
    for i in range(count):
        symbol = QgsMarkerSymbol.createSimple({"size": "2.4", "outline_style": "no"})
        if i == count // 2:
            symbol.setColor(QColor(DEFAULT_NEUTRAL_COLOR))
            label = f"within +/-{tol:g}"
        else:
            symbol.setColor(ramp.color(i / (count - 1)))
            if i == 0:
                label = f"< {bounds[1]:g}"
            elif i == count - 1:
                label = f"> {bounds[-2]:g}"
            else:
                label = f"{bounds[i]:g} to {bounds[i + 1]:g}"
        ranges.append(QgsRendererRange(bounds[i], bounds[i + 1], symbol, label))
    layer.setRenderer(QgsGraduatedSymbolRenderer(meta["field"], ranges))
    _save_qml(layer, "over_under_drill")


def style_roads(layer):
    spec = (
        ("HAUL", "#d95f02", "1.2", "HAUL"),
        ("RAMP", "#fc8d62", "0.9", "RAMP"),
        ("ACCESS", "#666666", "0.6", "ACCESS"),
        ("SERVICE", "#999999", "0.4", "SERVICE"),
    )
    cats = []
    for value, color, width, label in spec:
        symbol = QgsLineSymbol.createSimple({"color": color, "width": width})
        cats.append(QgsRendererCategory(value, symbol, label))
    other = QgsLineSymbol.createSimple({"color": "#000000", "width": "0.3"})
    cats.append(QgsRendererCategory("", other, "other"))
    layer.setRenderer(QgsCategorizedSymbolRenderer("CLASS", cats))
    _save_qml(layer, "roads_by_class")


def style_equipment(layer):
    spec = (
        ("TRUCK", "circle", "#1b9e77"),
        ("SHOVEL", "square", "#d95f02"),
        ("DRILL", "triangle", "#7570b3"),
        ("DOZER", "diamond", "#e6ab02"),
        ("GRADER", "star", "#66a61e"),
    )
    cats = []
    for value, shape, color in spec:
        symbol = QgsMarkerSymbol.createSimple(
            {"name": shape, "color": color, "size": "3.4", "outline_color": "#222222"}
        )
        cats.append(QgsRendererCategory(value, symbol, value))
    other = QgsMarkerSymbol.createSimple({"name": "circle", "color": "#999999", "size": "2.6"})
    cats.append(QgsRendererCategory("", other, "other"))
    layer.setRenderer(QgsCategorizedSymbolRenderer("TYPE", cats))
    _save_qml(layer, "equipment_by_type")


def style_topo(layer):
    layer.renderer().setSymbol(
        QgsLineSymbol.createSimple({"color": "#8c6d46", "width": "0.2"})
    )
    apply_topo_settings(layer, {"elevation_column": "ELEVATION"})
    _save_qml(layer, "topo_contours")


def make_layer(uri, name):
    layer = QgsVectorLayer(uri, name, "memory")
    assert layer.isValid(), uri
    return layer


def build_styles():
    for uri, name, fn in (
        (DRILL_URI, "Drill holes", style_over_under_drill),
        (ROAD_URI, "Roads", style_roads),
        (EQUIPMENT_URI, "Equipment", style_equipment),
        (TOPO_URI, "Topo contours", style_topo),
    ):
        fn(make_layer(uri, name))


def _label(layout, item_id, text, x, y, w, h, size=10, bold=False):
    label = QgsLayoutItemLabel(layout)
    label.setId(item_id)
    label.setText(text)
    font = label.font()
    font.setPointSize(size)
    font.setBold(bold)
    label.setFont(font)
    layout.addLayoutItem(label)
    label.attemptMove(QgsLayoutPoint(x, y, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    label.attemptResize(QgsLayoutSize(w, h, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    return label


def build_layout(project):
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(atlas.LAYOUT_NAME)
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", QgsLayoutItemPage.Orientation.Landscape)
    mm = QgsUnitTypes.LayoutUnit.LayoutMillimeters

    _label(layout, atlas.TITLE_ID, "Drill and Blast", 10, 8, 200, 10, size=16, bold=True)
    _label(layout, atlas.BLAST_ID, "Blast: [% @atlas_pagename %]", 10, 18, 200, 7, size=11)

    map_item = QgsLayoutItemMap(layout)
    map_item.setId(atlas.MAP_ID)
    layout.addLayoutItem(map_item)
    map_item.attemptMove(QgsLayoutPoint(10, 28, mm))
    map_item.attemptResize(QgsLayoutSize(200, 170, mm))
    map_item.setFrameEnabled(True)
    map_item.setAtlasDriven(True)
    map_item.setAtlasScalingMode(QgsLayoutItemMap.AtlasScalingMode.Auto)
    map_item.setAtlasMargin(0.1)

    legend = QgsLayoutItemLegend(layout)
    legend.setId(atlas.LEGEND_ID)
    legend.setLinkedMap(map_item)
    legend.setAutoUpdateModel(True)
    layout.addLayoutItem(legend)
    legend.attemptMove(QgsLayoutPoint(215, 28, mm))

    scalebar = QgsLayoutItemScaleBar(layout)
    scalebar.setId(atlas.SCALEBAR_ID)
    scalebar.setLinkedMap(map_item)
    layout.addLayoutItem(scalebar)
    scalebar.attemptMove(QgsLayoutPoint(215, 180, mm))

    _label(
        layout,
        atlas.IMAGERY_ID,
        "Imagery: none",
        215,
        160,
        75,
        8,
        size=8,
    )
    _label(
        layout,
        "printed",
        "Printed [% format_date(now(), 'yyyy-MM-dd') %]",
        215,
        168,
        75,
        6,
        size=8,
    )
    return layout


def build_qpt(project):
    layout = build_layout(project)
    ok = layout.saveAsTemplate(atlas.TEMPLATE_PATH, QgsReadWriteContext())
    assert ok, "could not write .qpt"
    print("wrote", atlas.TEMPLATE_PATH)


def _styled(uri, name, style_id):
    layer = make_layer(uri, name)
    msg, ok = layer.loadNamedStyle(registry.qml_path(style_id))
    assert ok, msg
    return layer


def build_templates():
    project = QgsProject()
    root = project.layerTreeRoot()

    imagery = root.addGroup("Imagery")
    del imagery  # empty placeholder: add underlays via Browser > Imagery

    blasts = make_layer(BLAST_URI, "Blast polygons")
    blasts.renderer().symbol().setColor(QColor(0, 0, 0, 0))
    blasts.renderer().symbol().symbolLayer(0).setStrokeColor(QColor("#222222"))
    blasts.renderer().symbol().symbolLayer(0).setStrokeWidth(0.5)
    holes = _styled(DRILL_URI, "Drill holes", "over_under_drill")
    roads = _styled(ROAD_URI, "Roads", "roads_by_class")
    equipment = _styled(EQUIPMENT_URI, "Equipment", "equipment_by_type")
    topo = _styled(TOPO_URI, "Topo contours", "topo_contours")

    for layer in (blasts, holes, roads, equipment, topo):
        project.addMapLayer(layer, False)

    blast_group = root.addGroup("Drill and Blast")
    blast_group.addLayer(holes)
    blast_group.addLayer(blasts)
    context_group = root.addGroup("Site context")
    for layer in (equipment, roads, topo):
        context_group.addLayer(layer)

    for name, group in (
        ("drill_and_blast.qlr", blast_group),
        ("site_context.qlr", context_group),
    ):
        path = catalog.layer_definition_path(name)
        ok, error = QgsLayerDefinition.exportLayerDefinition(path, [group])
        assert ok, error
        print("wrote", path)

    layout = atlas.load_template_layout(project)
    project.layoutManager().addLayout(layout)
    atlas.configure_layout_items(layout, project)
    atlas.setup_atlas(layout, blasts, "BLAST_ID")

    path = catalog.project_template_path("drill_and_blast")
    project.setFileName(path)
    assert project.write(path), "could not write .qgz"
    print("wrote", path)


def main():
    app = QgsApplication([], False)
    app.initQgis()
    try:
        build_styles()
        scratch = QgsProject()
        build_qpt(scratch)
        build_templates()
    finally:
        app.exitQgis()


if __name__ == "__main__":
    main()
