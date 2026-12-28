"""Tests for mine-maps batch 4 (bundled styles, blast atlas, templates).

Pure tests run without QGIS. QGIS-gated tests use memory layers and a temp
folder, so no Snowflake connection is needed.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_grid.agent import style_spec  # noqa: E402
from local_grid.layouts import expressions  # noqa: E402
from local_grid.styles import registry  # noqa: E402
from local_grid.templates import catalog  # noqa: E402

try:
    from qgis.core import QgsApplication

    _HAS_QGIS = True
except Exception:  # pragma: no cover
    _HAS_QGIS = False


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestToleranceSpec(unittest.TestCase):
    def test_breaks_have_neutral_band_and_symmetric_outer_classes(self):
        edges = style_spec.diverging_breaks_with_tolerance(-5.0, 3.0, 0.0, 5, 1.0)
        self.assertEqual(len(edges), 6)  # 5 classes
        self.assertEqual(edges[2:4], [-1.0, 1.0])  # neutral class [-tol, +tol]
        self.assertAlmostEqual(edges[0], -5.0)
        self.assertAlmostEqual(edges[-1], 5.0)  # symmetric around the centre
        self.assertAlmostEqual(edges[1] - edges[0], edges[5] - edges[4])

    def test_breaks_respect_non_zero_center(self):
        edges = style_spec.diverging_breaks_with_tolerance(0.0, 4.0, 2.0, 3, 0.5)
        self.assertEqual(len(edges), 4)  # 3 classes: 1 per side + neutral
        self.assertEqual(edges[1:3], [1.5, 2.5])

    def test_even_class_count_rounds_to_odd_and_min_one_per_side(self):
        self.assertEqual(
            len(style_spec.diverging_breaks_with_tolerance(-4, 4, 0, 4, 1)), 6
        )
        self.assertEqual(
            len(style_spec.diverging_breaks_with_tolerance(-4, 4, 0, 2, 1)), 4
        )

    def test_data_inside_tolerance_still_gets_outer_classes(self):
        edges = style_spec.diverging_breaks_with_tolerance(-0.2, 0.2, 0.0, 5, 1.0)
        self.assertEqual(edges, sorted(edges))
        self.assertGreater(edges[-1], 1.0)
        self.assertEqual(edges[2:4], [-1.0, 1.0])

    def test_zero_tolerance_collapses_neutral_band(self):
        edges = style_spec.diverging_breaks_with_tolerance(-2, 2, 0, 3, 0)
        self.assertEqual(edges[1], edges[2])

    def test_validate_tolerance_and_neutral_color(self):
        spec = style_spec.validate_style_spec(
            {"mode": "diverging", "field": "V", "tolerance": "1.5"}
        )
        self.assertEqual(spec["tolerance"], 1.5)
        self.assertEqual(spec["neutral_color"], style_spec.DEFAULT_NEUTRAL_COLOR)
        self.assertEqual(
            style_spec.validate_style_spec({"mode": "diverging", "field": "V"})[
                "tolerance"
            ],
            0.0,
        )
        for bad in (
            {"tolerance": -1},
            {"tolerance": "abc"},
            {"tolerance": float("nan")},
            {"tolerance": float("inf")},
            {"neutral_color": "grey"},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                style_spec.validate_style_spec(
                    {"mode": "diverging", "field": "V", **bad}
                )

    def test_tolerance_is_ignored_outside_diverging_mode(self):
        spec = style_spec.validate_style_spec(
            {"mode": "graduated", "field": "V", "tolerance": -9}
        )
        self.assertNotIn("tolerance", spec)

    def test_map_spec_passes_tolerance_through(self):
        spec = {
            "layer": {
                "encoding": {
                    "colorColumn": "V",
                    "colorScale": "diverging",
                    "tolerance": 2,
                }
            }
        }
        style = style_spec.style_from_map_spec(spec, ["V"])
        self.assertEqual((style["mode"], style["tolerance"]), ("diverging", 2.0))
        spec["layer"]["encoding"]["tolerance"] = -2  # invalid -> safe default
        self.assertEqual(
            style_spec.style_from_map_spec(spec, ["V"]), style_spec.default_style()
        )
        del spec["layer"]["encoding"]["tolerance"]
        self.assertEqual(
            style_spec.style_from_map_spec(spec, ["V"])["tolerance"], 0.0
        )


class TestStyleRegistry(unittest.TestCase):
    def test_every_style_has_meta_and_qml(self):
        for style_id in registry.STYLE_IDS:
            meta = registry.get_style(style_id)
            self.assertEqual(meta["id"], style_id)
            self.assertTrue(os.path.isfile(registry.qml_path(style_id)), style_id)
        self.assertEqual(len(registry.list_styles()), 4)

    def test_unknown_style_is_rejected(self):
        for call in (registry.get_style, registry.qml_path):
            with self.assertRaises(ValueError):
                call("../etc/passwd")

    def test_resolve_overrides(self):
        self.assertEqual(
            registry.resolve_overrides("over_under_drill"), ("DEVIATION", 1.0)
        )
        self.assertEqual(
            registry.resolve_overrides("over_under_drill", " DEV ", 2.5), ("DEV", 2.5)
        )
        self.assertEqual(registry.resolve_overrides("roads_by_class"), ("CLASS", None))
        with self.assertRaises(ValueError):
            registry.resolve_overrides("roads_by_class", tolerance=1.0)
        for bad in (-1, "x", float("nan")):
            with self.assertRaises(ValueError):
                registry.resolve_overrides("over_under_drill", tolerance=bad)


class TestAtlasExpressions(unittest.TestCase):
    def test_field_quoting(self):
        self.assertEqual(expressions.quote_field("BLAST_ID"), '"BLAST_ID"')
        self.assertEqual(expressions.quote_field('A"B'), '"A""B"')
        with self.assertRaises(ValueError):
            expressions.quote_field("")

    def test_page_name_and_filename(self):
        self.assertEqual(
            expressions.page_name_expression("BLAST_ID"), 'to_string("BLAST_ID")'
        )
        self.assertIn(
            "regexp_replace(to_string(\"BLAST_ID\")",
            expressions.filename_expression("BLAST_ID"),
        )
        self.assertTrue(expressions.filename_expression("B").startswith("'blast_' ||"))

    def test_filter_expression(self):
        self.assertIsNone(expressions.filter_expression("B", []))
        self.assertEqual(
            expressions.filter_expression("BLAST_ID", ["1", "O'Neil"]),
            "to_string(\"BLAST_ID\") IN ('1', 'O''Neil')",
        )

    def test_parse_ids_and_safe_filename(self):
        self.assertEqual(
            expressions.parse_blast_ids("a, b\n,a, ,c"), ["a", "b", "c"]
        )
        self.assertEqual(expressions.parse_blast_ids(""), [])
        self.assertEqual(expressions.safe_filename("N/12 A"), "blast_N_12_A")


class TestTemplateCatalog(unittest.TestCase):
    def test_bundled_files_exist(self):
        for template_id in catalog.project_template_ids():
            self.assertTrue(os.path.isfile(catalog.project_template_path(template_id)))
        for name in catalog.LAYER_DEFINITIONS:
            self.assertTrue(os.path.isfile(catalog.layer_definition_path(name)))
        self.assertTrue(
            (ROOT / "local_grid" / "layouts" / "drill_and_blast_atlas.qpt").exists()
        )

    def test_unknown_ids_are_rejected(self):
        with self.assertRaises(ValueError):
            catalog.project_template_path("nope")
        with self.assertRaises(ValueError):
            catalog.layer_definition_path("../x.qlr")

    def test_copy_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "mine")
            path = catalog.copy_project_template("drill_and_blast", target)
            self.assertEqual(path, os.path.join(tmp, "mine.qgz"))
            self.assertTrue(os.path.isfile(path))
            with open(path, "ab") as fh:
                fh.write(b"x")
            size = os.path.getsize(path)
            with self.assertRaises(FileExistsError):
                catalog.copy_project_template("drill_and_blast", path)
            self.assertEqual(os.path.getsize(path), size)
            with self.assertRaises(FileNotFoundError):
                catalog.copy_project_template(
                    "drill_and_blast", os.path.join(tmp, "missing", "p.qgz")
                )


class TestWiring(unittest.TestCase):
    def test_menu_actions_are_gated_by_mine_grids(self):
        src = _read("qgis_snowflake_connector.py")
        for text in (
            "Apply mine-map style...",
            "Export blast atlas PDF...",
            "New mine map from template...",
            "action.setVisible(local_grid_crs.is_enabled())",
            "for action in self.mine_map_actions:",
        ):
            self.assertIn(text, src)

    def test_templates_doc_exists(self):
        self.assertTrue((ROOT / "doc" / "mine-map-templates.md").exists())

    def test_ui_never_overwrites_or_executes(self):
        src = _read("local_grid/mine_maps_ui.py")
        self.assertIn("copy_project_template", src)
        self.assertIsNone(re.search(r"(?<![.\w])(exec|eval)\(", src))


@unittest.skipUnless(_HAS_QGIS, "PyQGIS not available")
class TestWithQgis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QgsApplication([], False)
        cls.app.initQgis()

    @classmethod
    def tearDownClass(cls):
        cls.app.exitQgis()

    def _points(self, fields="field=DEVIATION:double&field=TYPE:string&field=BLAST_ID:string"):
        from qgis.core import QgsFeature, QgsGeometry, QgsVectorLayer

        layer = QgsVectorLayer(f"Point?{fields}", "p", "memory")
        feats = []
        for value, tag in ((-4.0, "TRUCK"), (0.5, "DRILL"), (1.0, "TRUCK"), (4.0, "X")):
            feat = QgsFeature(layer.fields())
            feat.setGeometry(QgsGeometry.fromWkt("POINT(0 0)"))
            feat.setAttributes([value, tag, "B1"])
            feats.append(feat)
        layer.dataProvider().addFeatures(feats)
        return layer

    def _lines(self):
        from qgis.core import QgsVectorLayer

        return QgsVectorLayer(
            "LineString?field=CLASS:string&field=KIND:string&field=ELEVATION:double",
            "l",
            "memory",
        )

    def test_diverging_tolerance_gives_grey_neutral_band(self):
        from local_grid.agent.style_apply import apply_style_spec

        layer = self._points()
        apply_style_spec(
            layer,
            {"mode": "diverging", "field": "DEVIATION", "classes": 5, "tolerance": 1.0},
        )
        ranges = layer.renderer().ranges()
        self.assertEqual(len(ranges), 5)
        neutral = ranges[2]
        self.assertAlmostEqual(neutral.lowerValue(), -1.0)
        self.assertAlmostEqual(neutral.upperValue(), 1.0)
        self.assertEqual(neutral.symbol().color().name(), "#bdbdbd")
        self.assertNotEqual(ranges[0].symbol().color().name(), "#bdbdbd")
        self.assertNotEqual(ranges[4].symbol().color().name(), "#bdbdbd")

    def test_zero_tolerance_keeps_previous_behaviour(self):
        from local_grid.agent.style_apply import apply_style_spec

        layer = self._points()
        apply_style_spec(
            layer, {"mode": "diverging", "field": "DEVIATION", "classes": 4, "center": 1}
        )
        self.assertEqual(len(layer.renderer().ranges()), 4)

    def test_bundled_qml_applies_to_each_style(self):
        from local_grid.styles.apply_qml import apply_bundled_style

        layer = self._points()
        apply_bundled_style(layer, "over_under_drill")
        self.assertEqual(layer.renderer().type(), "graduatedSymbol")
        greys = [
            r for r in layer.renderer().ranges() if r.symbol().color().name() == "#bdbdbd"
        ]
        self.assertEqual(len(greys), 1)
        self.assertAlmostEqual(greys[0].lowerValue(), -1.0)
        self.assertAlmostEqual(greys[0].upperValue(), 1.0)

        apply_bundled_style(layer, "equipment_by_type")
        self.assertEqual(layer.renderer().type(), "categorizedSymbol")
        self.assertEqual(layer.renderer().classAttribute(), "TYPE")

        lines = self._lines()
        apply_bundled_style(lines, "roads_by_class")
        self.assertEqual(lines.renderer().type(), "categorizedSymbol")
        apply_bundled_style(lines, "topo_contours")
        self.assertTrue(lines.labelsEnabled())
        self.assertEqual(lines.labeling().settings().fieldName, "ELEVATION")

    def test_tolerance_and_field_overrides_rewrite_renderer(self):
        from qgis.core import QgsVectorLayer
        from local_grid.styles.apply_qml import apply_bundled_style

        layer = self._points()
        apply_bundled_style(layer, "over_under_drill", tolerance=2.0)
        ranges = layer.renderer().ranges()
        self.assertEqual(len(ranges), 5)
        self.assertAlmostEqual(ranges[2].lowerValue(), -2.0)
        self.assertAlmostEqual(ranges[2].upperValue(), 2.0)

        other = QgsVectorLayer("Point?field=DELTA:double", "o", "memory")
        apply_bundled_style(other, "over_under_drill", field="DELTA")
        self.assertEqual(other.renderer().classAttribute(), "DELTA")

        lines = self._lines()
        apply_bundled_style(lines, "roads_by_class", field="KIND")
        self.assertEqual(lines.renderer().classAttribute(), "KIND")
        lines2 = self._lines()
        apply_bundled_style(lines2, "topo_contours", field="CLASS")
        self.assertEqual(lines2.labeling().settings().fieldName, "CLASS")

    def test_bundled_style_rejects_bad_input(self):
        from local_grid.styles.apply_qml import apply_bundled_style

        with self.assertRaises(ValueError):  # missing field
            apply_bundled_style(self._points("field=OTHER:double"), "over_under_drill")
        with self.assertRaises(ValueError):  # wrong geometry
            apply_bundled_style(self._lines(), "equipment_by_type", field="CLASS")
        with self.assertRaises(ValueError):  # unknown style
            apply_bundled_style(self._points(), "nope")
        with self.assertRaises(ValueError):  # tolerance on categorized
            apply_bundled_style(self._points(), "equipment_by_type", tolerance=1)

    def _blast_project(self):
        from qgis.core import (
            QgsCoordinateReferenceSystem,
            QgsFeature,
            QgsGeometry,
            QgsProject,
            QgsVectorLayer,
        )

        project = QgsProject()
        project.setCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
        layer = QgsVectorLayer(
            "Polygon?crs=EPSG:3857&field=BLAST_ID:string", "Blasts", "memory"
        )
        feats = []
        for i, blast in enumerate(("N/1", "B2", "B3")):
            feat = QgsFeature(layer.fields())
            x = i * 100
            feat.setGeometry(
                QgsGeometry.fromWkt(
                    f"POLYGON(({x} 0, {x + 50} 0, {x + 50} 50, {x} 50, {x} 0))"
                )
            )
            feat.setAttributes([blast])
            feats.append(feat)
        layer.dataProvider().addFeatures(feats)
        project.addMapLayer(layer)
        return project, layer

    def test_atlas_layout_is_configured_from_template(self):
        from qgis.core import Qgis
        from local_grid.layouts import atlas

        project, layer = self._blast_project()
        layout = atlas.ensure_atlas_layout(project, layer, "BLAST_ID")
        again = atlas.ensure_atlas_layout(project, layer, "BLAST_ID", "\"BLAST_ID\" = 'B2'")
        self.assertIs(layout, again)  # updated, not duplicated
        self.assertEqual(len(project.layoutManager().layouts()), 1)
        a = layout.atlas()
        self.assertTrue(a.enabled())
        self.assertEqual(a.coverageLayer(), layer)
        self.assertEqual(a.pageNameExpression(), 'to_string("BLAST_ID")')
        self.assertTrue(a.filterFeatures())
        self.assertTrue(layout.itemById("map").atlasDriven())
        scalebar = layout.itemById("scalebar")
        self.assertEqual(scalebar.units(), Qgis.DistanceUnit.Meters)  # from project CRS
        self.assertEqual(scalebar.unitLabel(), "m")
        with self.assertRaises(ValueError):
            atlas.setup_atlas(layout, layer, "NOPE")

    def test_atlas_scale_bar_has_a_width_and_fits_the_page(self):
        """The template's fixed segment size is 0, which draws an empty bar."""
        from qgis.core import QgsScaleBarSettings
        from local_grid.layouts import atlas

        project, layer = self._blast_project()
        layout = atlas.ensure_atlas_layout(project, layer, "BLAST_ID")
        scalebar = layout.itemById("scalebar")
        self.assertEqual(
            scalebar.segmentSizeMode(),
            QgsScaleBarSettings.SegmentSizeMode.SegmentSizeFitWidth,
        )
        page_width = layout.pageCollection().page(0).pageSize().width()
        self.assertLess(scalebar.pos().x() + scalebar.maximumBarWidth(), page_width)

    def test_atlas_footer_labels_sit_below_the_scale_bar(self):
        """Legend content must not cover Imagery / Printed in the right column."""
        from local_grid.layouts import atlas

        project, layer = self._blast_project()
        layout = atlas.ensure_atlas_layout(project, layer, "BLAST_ID")
        scalebar = layout.itemById("scalebar")
        imagery = layout.itemById("imagery_date")
        printed = layout.itemById("printed")
        page_height = layout.pageCollection().page(0).pageSize().height()
        self.assertGreater(imagery.pos().y(), scalebar.pos().y())
        self.assertGreater(printed.pos().y(), scalebar.pos().y())
        self.assertLessEqual(imagery.pos().y() + imagery.rect().height(), page_height)
        self.assertLessEqual(printed.pos().y() + printed.rect().height(), page_height)

    def test_imagery_label_lists_visible_imagery_layers(self):
        from qgis.core import QgsVectorLayer
        from local_grid.layouts import atlas

        project, _layer = self._blast_project()
        self.assertEqual(atlas.imagery_label_text(project), "Imagery: none")
        group = project.layerTreeRoot().addGroup("Imagery")
        img = QgsVectorLayer("Point", "Jan flight", "memory")
        project.addMapLayer(img, False)
        group.addLayer(img)
        self.assertEqual(atlas.imagery_label_text(project), "Imagery: Jan flight")

    def test_export_one_pdf_per_blast(self):
        from local_grid.layouts import atlas

        project, layer = self._blast_project()
        layout = atlas.ensure_atlas_layout(project, layer, "BLAST_ID")
        with tempfile.TemporaryDirectory() as tmp:
            count, error = atlas.export_blast_pdfs(layout, tmp)
            self.assertEqual(error, "")
            self.assertEqual(count, 3)
            names = sorted(os.listdir(tmp))
            self.assertEqual(names, ["blast_B2.pdf", "blast_B3.pdf", "blast_N_1.pdf"])
            for name in names:
                self.assertGreater(os.path.getsize(os.path.join(tmp, name)), 0)

            filtered = atlas.ensure_atlas_layout(
                project, layer, "BLAST_ID", expressions.filter_expression("BLAST_ID", ["B3"])
            )
            sub = os.path.join(tmp, "only")
            count, error = atlas.export_blast_pdfs(filtered, sub)
            self.assertEqual((count, error), (1, ""))
            self.assertEqual(os.listdir(sub), ["blast_B3.pdf"])

    def test_export_reports_empty_atlas(self):
        from local_grid.layouts import atlas

        project, layer = self._blast_project()
        layout = atlas.ensure_atlas_layout(
            project, layer, "BLAST_ID", expressions.filter_expression("BLAST_ID", ["none"])
        )
        with tempfile.TemporaryDirectory() as tmp:
            count, error = atlas.export_blast_pdfs(layout, tmp)
        self.assertEqual(count, 0)
        self.assertIn("no features", error)

    def test_layer_definitions_load_without_snowflake(self):
        from qgis.core import QgsLayerDefinition, QgsProject

        for name, expected in (("drill_and_blast.qlr", 2), ("site_context.qlr", 3)):
            project = QgsProject()
            ok, error = QgsLayerDefinition.loadLayerDefinition(
                catalog.layer_definition_path(name),
                project,
                project.layerTreeRoot(),
            )
            self.assertTrue(ok, error)
            self.assertEqual(len(project.mapLayers()), expected, name)

    def test_project_template_opens_with_atlas_and_styles(self):
        from qgis.core import QgsProject

        with tempfile.TemporaryDirectory() as tmp:
            path = catalog.copy_project_template(
                "drill_and_blast", os.path.join(tmp, "mine")
            )
            project = QgsProject()
            self.assertTrue(project.read(path))
            names = {layer.name() for layer in project.mapLayers().values()}
            self.assertEqual(
                names,
                {"Blast polygons", "Drill holes", "Roads", "Equipment", "Topo contours"},
            )
            self.assertIsNotNone(project.layerTreeRoot().findGroup("Imagery"))
            layout = project.layoutManager().layoutByName("Drill and Blast atlas")
            self.assertIsNotNone(layout)
            self.assertTrue(layout.atlas().enabled())
            holes = project.mapLayersByName("Drill holes")[0]
            self.assertEqual(holes.renderer().type(), "graduatedSymbol")


if __name__ == "__main__":
    unittest.main()
