"""Tests for the local grid / mine maps feature (custom Cartesian CRS).

Pure tests run without QGIS (as in CI). Tests that need PyQGIS are skipped
when ``qgis`` cannot be imported; run them with the QGIS Python interpreter.
"""

from __future__ import annotations

import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_grid import crs_resolver  # noqa: E402
from local_grid.project_crs import (  # noqa: E402
    ACTION_NONE,
    ACTION_SET,
    ACTION_WARN,
    decide_action,
)

try:
    from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsUnitTypes

    _HAS_QGIS = True
except Exception:  # pragma: no cover - CI has no QGIS
    _HAS_QGIS = False


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestGridTemplatesAndParsing(unittest.TestCase):
    def test_template_wkt_has_unit_and_axes(self):
        wkt = crs_resolver.build_engcrs_wkt("Morenci", "usft")
        self.assertTrue(wkt.startswith('ENGCRS["Morenci"'))
        self.assertIn('LENGTHUNIT["US survey foot",0.3048006096012192]', wkt)
        self.assertIn("east", wkt)
        self.assertIn("north", wkt)

    def test_template_name_quotes_are_sanitized(self):
        wkt = crs_resolver.build_engcrs_wkt('My "pit"', "m")
        self.assertIn("ENGCRS[\"My 'pit'\"", wkt)

    def test_unknown_unit_rejected(self):
        with self.assertRaises(ValueError):
            crs_resolver.build_engcrs_wkt("x", "km")

    def test_roundtrip(self):
        grids = {0: {"name": "A", "wkt": "W", "unit": "foot"}}
        raw = crs_resolver.serialize_mine_grids(grids)
        self.assertEqual(crs_resolver.parse_mine_grids(raw), grids)

    def test_parse_is_tolerant(self):
        self.assertEqual(crs_resolver.parse_mine_grids(""), {})
        self.assertEqual(crs_resolver.parse_mine_grids("{not json"), {})
        self.assertEqual(crs_resolver.parse_mine_grids("[1, 2]"), {})
        raw = json.dumps(
            {
                "x": {"name": "bad srid", "wkt": "W"},
                "1": {"name": "no wkt"},
                "2": "not a dict",
                "3": {"wkt": "W3"},
            }
        )
        parsed = crs_resolver.parse_mine_grids(raw)
        self.assertEqual(list(parsed), [3])
        self.assertEqual(parsed[3]["name"], "SRID 3")

    def test_grid_hint(self):
        self.assertEqual(crs_resolver.format_grid_hint({}), "")
        hint = crs_resolver.format_grid_hint(
            {0: {"name": "Morenci grid", "wkt": "W", "unit": "feet"}}
        )
        self.assertIn("SRID 0 = Morenci grid (unit: feet)", hint)
        self.assertIn("Never use ST_TRANSFORM", hint)


class TestCortexCartesianAwareness(unittest.TestCase):
    def test_sql_prompt_includes_grid_hint_only_when_given(self):
        from helpers.cortex import build_sql_prompt

        plain = build_sql_prompt("q", "T(GEO GEOMETRY)", "DB", "S")
        self.assertNotIn("Local mine grid", plain)
        hint = crs_resolver.format_grid_hint(
            {0: {"name": "G", "wkt": "W", "unit": "feet"}}
        )
        hinted = build_sql_prompt("q", "T(GEO GEOMETRY)", "DB", "S", grid_hint=hint)
        self.assertIn("Local mine grid", hinted)
        self.assertLess(hinted.index("Local mine grid"), hinted.index("Database:"))

    def test_map_context_extent_label(self):
        from helpers.cortex import build_map_context

        default = build_map_context("POLYGON((0 0))", 1000, "EPSG:4326", [])
        self.assertIn("Extent (EPSG:4326 WKT):", default)
        local = build_map_context(
            "POLYGON((0 0))",
            1000,
            "Mine grid",
            [],
            extent_crs_label="local grid XY, feet, not lon/lat",
        )
        self.assertIn("Extent (local grid XY, feet, not lon/lat WKT):", local)


class TestProjectCrsDecision(unittest.TestCase):
    def test_matrix(self):
        self.assertEqual(decide_action(False, 0, False), ACTION_NONE)
        self.assertEqual(decide_action(True, 0, True), ACTION_NONE)
        self.assertEqual(decide_action(True, 0, False), ACTION_SET)
        self.assertEqual(decide_action(True, 2, False), ACTION_WARN)


class TestWiring(unittest.TestCase):
    """Source-level checks (CI runs without QGIS)."""

    def test_provider_uses_resolver(self):
        src = _read("providers/sf_vector_data_provider.py")
        self.assertIn("resolve_srid_crs(self._connection_name, self._srid)", src)
        self.assertNotIn("fromEpsgId(int(self._srid))", src)

    def test_srid_zero_not_coerced_to_4326(self):
        item = _read("entities/sf_data_item.py")
        self.assertNotIn("or 4326", item)
        imp = _read("processing/import_from_snowflake.py")
        self.assertNotIn("or 4326", imp)
        dlg = _read("dialogs/sf_spatial_filter_dialog.py")
        self.assertIn("default_srid = 0 if self.geo_column_type", dlg)

    def test_filter_paths_use_local_xy(self):
        self.assertIn("local_xy: bool = False", _read("helpers/geometry_filter.py"))
        for rel in (
            "dialogs/sf_spatial_filter_dialog.py",
            "processing/extract_by_location.py",
        ):
            self.assertIn("local_xy=", _read(rel), rel)

    def test_cortex_task_passes_grid_hint(self):
        src = _read("tasks/sf_cortex_complete_task.py")
        self.assertIn("grid_hint=format_grid_hint(", src)

    def test_map_brief_extent_is_cartesian_aware(self):
        src = _read("helpers/map_capture.py")
        self.assertIn("_canvas_extent_for_brief", src)
        self.assertIn("extent_crs_label=extent_crs_label", src)


@unittest.skipUnless(_HAS_QGIS, "PyQGIS not available")
class TestResolverWithQgis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QgsApplication([], False)
        cls.app.initQgis()

    @classmethod
    def tearDownClass(cls):
        cls.app.exitQgis()

    def _resolve(self, srid, grids):
        with mock.patch.object(crs_resolver, "get_mine_grids", return_value=grids):
            return crs_resolver.resolve_srid_crs("conn", srid)

    def test_srid_zero_without_mapping_is_invalid(self):
        self.assertFalse(self._resolve(0, {}).isValid())
        self.assertFalse(self._resolve(None, {}).isValid())
        self.assertFalse(self._resolve("", {}).isValid())

    def test_epsg_without_mapping(self):
        self.assertEqual(self._resolve("4326", {}).authid(), "EPSG:4326")

    def test_mapping_gives_engineering_crs_with_units(self):
        wkt = crs_resolver.build_engcrs_wkt("Morenci", "ft")
        crs = self._resolve("0", {0: {"name": "Morenci", "wkt": wkt, "unit": "feet"}})
        self.assertTrue(crs.isValid())
        self.assertTrue(crs_resolver.is_engineering_crs(crs))
        self.assertIn("feet", QgsUnitTypes.toString(crs.mapUnits()).lower())

    def test_mapping_beats_colliding_epsg_code(self):
        wkt = crs_resolver.build_engcrs_wkt("Collides", "m")
        crs = self._resolve(3857, {3857: {"name": "x", "wkt": wkt, "unit": "metres"}})
        self.assertTrue(crs_resolver.is_engineering_crs(crs))

    def test_validate_wkt(self):
        good = crs_resolver.build_engcrs_wkt("g", "usft")
        error, unit = crs_resolver.validate_mine_grid_wkt(good)
        self.assertIsNone(error)
        self.assertIn("feet", unit.lower())
        geographic = QgsCoordinateReferenceSystem("EPSG:4326").toWkt()
        self.assertIsNotNone(crs_resolver.validate_mine_grid_wkt(geographic)[0])
        self.assertIsNotNone(crs_resolver.validate_mine_grid_wkt("garbage")[0])

    def _memory_layer(self, crs_def):
        from qgis.core import QgsFeature, QgsGeometry, QgsVectorLayer

        layer = QgsVectorLayer(f"Polygon?crs={crs_def}", "f", "memory")
        feat = QgsFeature()
        feat.setGeometry(QgsGeometry.fromWkt("POLYGON((0 0,10 0,10 10,0 10,0 0))"))
        layer.dataProvider().addFeatures([feat])
        return layer

    def test_filter_geometry_local_xy_is_not_transformed(self):
        from helpers.geometry_filter import collect_filter_geometry

        layer = self._memory_layer("EPSG:3857")
        wkt, _info = collect_filter_geometry(
            layer, False, target_crs=None, local_xy=True
        )
        self.assertIn("10 10", wkt)

    def test_filter_geometry_rejects_local_grid_vs_epsg(self):
        from helpers.geometry_filter import GeometryFilterError, collect_filter_geometry

        layer = self._memory_layer("EPSG:3857")
        grid = QgsCoordinateReferenceSystem.fromWkt(
            crs_resolver.build_engcrs_wkt("g", "ft")
        )
        with self.assertRaises(GeometryFilterError):
            collect_filter_geometry(layer, False, target_crs=grid)


if __name__ == "__main__":
    unittest.main()
