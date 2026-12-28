"""Tests for large-data handling (mine maps, batch 2): windows, bins, cache, topo.

Pure tests run without QGIS (as in CI). Tests that need PyQGIS are skipped
when ``qgis`` cannot be imported; run them with the QGIS Python interpreter.
"""

from __future__ import annotations

import importlib.util
import pathlib
import re
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_grid.large_data import window as win  # noqa: E402

try:
    from qgis.core import QgsApplication

    _HAS_QGIS = True
except Exception:  # pragma: no cover - CI has no QGIS
    _HAS_QGIS = False


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


GPS = {
    "kind": "gps",
    "time_column": "TS",
    "start": "2026-01-05 06:00:00",
    "end": "2026-01-05 12:00:00",
}


class TestWindowValidation(unittest.TestCase):
    def test_valid_gps_window(self):
        self.assertIsNone(win.validate_window(GPS))

    def test_full_day_is_refused(self):
        day = dict(GPS, start="2026-01-05 00:00:00", end="2026-01-06 00:00:00")
        error = win.validate_window(day)
        self.assertIn("at most 12 hours", error)
        self.assertIn("bins", error)

    def test_just_over_cap_shows_distinguishable_requested_hours(self):
        """12h+1s must not round to the same digits as the 12-hour cap."""
        over = dict(
            GPS,
            start="2026-01-05 00:00:00",
            end="2026-01-05 12:00:01",
        )
        error = win.validate_window(over)
        self.assertIn("at most 12 hours", error)
        self.assertNotIn("12.00 hours", error)
        # .1f rounded 12h+1s to "12.0"; use enough decimals to show it is over.
        self.assertNotIn("requested 12.0)", error)
        self.assertRegex(error, r"requested 12\.00\d+")

    def test_missing_bounds_are_refused(self):
        for broken in (
            {"kind": "gps", "time_column": "TS"},
            {"kind": "gps", "time_column": "TS", "start": "2026-01-05 06:00:00"},
            {"kind": "gps", "time_column": "TS", "start": "x", "end": "y"},
        ):
            self.assertIn("refused", win.validate_window(broken))

    def test_bad_ranges_and_kinds(self):
        self.assertIn("after its start", win.validate_window(dict(GPS, end=GPS["start"])))
        self.assertIn("Unknown window kind", win.validate_window(dict(GPS, kind="x")))
        self.assertIn("column is required", win.validate_window(dict(GPS, time_column="")))
        self.assertIsNotNone(win.validate_window({}))
        tz = dict(GPS, start="2026-01-05T06:00:00+02:00")
        self.assertIn("refused", win.validate_window(tz))

    def test_equipment_rules(self):
        self.assertIn(
            "equipment column", win.validate_window(dict(GPS, equipment=["T1"]))
        )
        ok = dict(GPS, equipment=["T1"], equipment_column="TRUCK")
        self.assertIsNone(win.validate_window(ok))
        many = dict(ok, equipment=[f"T{i}" for i in range(win.MAX_EQUIPMENT_IDS + 1)])
        self.assertIn("At most", win.validate_window(many))

    def test_topo_is_single_date(self):
        topo = {"kind": "topo", "time_column": "SURVEY", "start": "2026-01-05", "end": "2026-01-05"}
        self.assertIsNone(win.validate_window(topo))
        self.assertIn("single survey date", win.validate_window(dict(topo, end="2026-01-06")))

    def test_binned_window_can_be_long_but_not_unbounded(self):
        week = dict(GPS, start="2026-01-01 00:00:00", end="2026-01-08 00:00:00")
        self.assertIsNotNone(win.validate_window(week))
        self.assertIsNone(win.validate_window(week, max_hours=None))


class TestLiveWindowNotice(unittest.TestCase):
    def test_gps_window_warns_about_the_row_cap(self):
        from helpers.limits import DEFAULT_ROW_LIMIT

        notice = win.live_window_notice(GPS)
        self.assertIsNotNone(notice)
        self.assertIn(f"{DEFAULT_ROW_LIMIT:,}", notice)
        self.assertIn("cache", notice.lower())

    def test_topo_and_empty_windows_have_no_notice(self):
        topo = {
            "kind": "topo",
            "time_column": "SURVEY",
            "start": "2026-01-05",
            "end": "2026-01-05",
        }
        self.assertIsNone(win.live_window_notice(topo))
        self.assertIsNone(win.live_window_notice({}))
        self.assertIsNone(win.live_window_notice(None))


class TestWindowSql(unittest.TestCase):
    def test_predicates_quote_and_escape(self):
        window = dict(
            GPS,
            time_column='T"S',
            equipment_column="TRUCK",
            equipment=["T1", "O'Brien", "x\\"],
        )
        clauses = win.window_predicates(window)
        self.assertEqual(clauses[0], "\"T\"\"S\" >= TO_TIMESTAMP_NTZ('2026-01-05 06:00:00')")
        self.assertEqual(clauses[1], "\"T\"\"S\" < TO_TIMESTAMP_NTZ('2026-01-05 12:00:00')")
        self.assertEqual(
            clauses[2], "\"TRUCK\" IN ('T1', 'O''Brien', 'x\\\\')"
        )

    def test_topo_predicate_uses_date(self):
        topo = {"kind": "topo", "time_column": "SURVEY", "start": "2026-01-05", "end": "2026-01-05"}
        self.assertEqual(
            win.window_predicates(topo),
            ['TO_DATE("SURVEY") = TO_DATE(\'2026-01-05 00:00:00\')'],
        )

    def test_sql_clause_suffix(self):
        self.assertEqual(win.window_sql_clause({}), "")
        self.assertEqual(win.window_sql_clause(None), "")
        self.assertTrue(win.window_sql_clause(GPS).startswith(" and "))

    def test_binning_sql(self):
        week = dict(GPS, start="2026-01-01 00:00:00", end="2026-01-08 00:00:00")
        sql = win.build_binning_sql('"DB"."S"."PINGS"', "GEOM", 50, 0, week)
        self.assertIn('FLOOR(ST_X("GEOM") / 50.0) * 50.0 AS BIN_X', sql)
        self.assertIn('FROM "DB"."S"."PINGS" WHERE "GEOM" IS NOT NULL', sql)
        self.assertIn("GROUP BY 1, 2", sql)
        self.assertIn("', 0) AS CELL", sql)
        self.assertIn("PING_COUNT", sql)
        from helpers.sql import sql_statement_is_read_only

        self.assertTrue(sql_statement_is_read_only(sql))

    def test_binning_rejects_bad_input(self):
        for size in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                win.build_binning_sql("T", "G", size, 0, GPS)
        with self.assertRaises(ValueError):
            win.build_binning_sql("T", "G", 10, 0, {"kind": "gps", "time_column": "TS"})
        too_long = dict(GPS, start="2026-01-01 00:00:00", end="2026-03-01 00:00:00")
        with self.assertRaises(ValueError):
            win.build_binning_sql("T", "G", 10, 0, too_long)

    def test_cache_select_sql(self):
        sql = win.cache_select_sql('"DB"."S"."T"', "GEOM", GPS, 100, ["MultiPoint", "Point"])
        self.assertIn('ST_ASWKB(t."GEOM") AS "__SF_WKB"', sql)
        self.assertIn("IN ('MultiPoint', 'Point')", sql)
        self.assertTrue(sql.endswith("LIMIT 100"))


class TestWindowUriAndCache(unittest.TestCase):
    def test_uri_roundtrip_has_no_spaces(self):
        encoded = win.encode_window(GPS)
        self.assertNotIn(" ", encoded)
        self.assertEqual(win.parse_window(encoded), GPS)

    def test_parse_is_tolerant(self):
        for raw in (None, "", "{bad", "[1]", "%5B1%5D"):
            self.assertEqual(win.parse_window(raw), {})

    def test_set_uri_window_replaces_and_removes(self):
        uri = "authcfg=abc table_name=T extent_mode=1"
        with_window = win.set_uri_window(uri, GPS)
        self.assertIn("window=", with_window)
        replaced = win.set_uri_window(with_window, dict(GPS, end="2026-01-05 07:00:00"))
        self.assertEqual(replaced.count("window="), 1)
        self.assertEqual(win.set_uri_window(replaced, None), uri)

    def test_decode_uri_keeps_window(self):
        src = _read("helpers/utils.py")
        self.assertIn('"window",', src)
        pattern = re.search(r"supported_keys = \[(.*?)\]", src, re.S).group(1)
        self.assertIn('"window"', pattern)

    def test_cache_key_is_stable_and_window_sensitive(self):
        args = ("conn", "S", "PINGS", "GEOM", "Point")
        key = win.window_cache_key(*args, GPS)
        self.assertEqual(key, win.window_cache_key(*args, dict(GPS)))
        self.assertEqual(len(key), 16)
        self.assertNotEqual(key, win.window_cache_key(*args, dict(GPS, end="2026-01-05 13:00:00")))
        self.assertNotEqual(
            key, win.window_cache_key("conn", "S", "PINGS", "GEOM", "LineString", GPS)
        )
        # Equivalent time spellings share one cache file.
        self.assertEqual(
            key, win.window_cache_key(*args, dict(GPS, start="2026-01-05T06:00:00"))
        )

    def test_cache_file_name_is_safe(self):
        self.assertEqual(win.cache_file_name("my pings/../x", "abc"), "my_pings_x_abc.gpkg")
        self.assertEqual(win.cache_file_name("***", "abc"), "layer_abc.gpkg")


class TestColumnClassification(unittest.TestCase):
    def test_groups(self):
        groups = win.classify_columns(
            [
                ("TS", "TIMESTAMP_NTZ"),
                ("D", "DATE"),
                ("TRUCK", "TEXT"),
                ("ELEV", "NUMBER"),
                ("RATE", "FLOAT"),
            ]
        )
        self.assertEqual(groups["time"], ["TS"])
        self.assertEqual(groups["date"], ["TS", "D"])
        self.assertEqual(groups["numeric"], ["ELEV", "RATE"])
        self.assertEqual(groups["other"], ["TRUCK"])

    def test_topo_settings_are_clamped(self):
        clean = win.sanitize_topo_settings(
            {"elevation_column": "ELEV", "min_scale": "-5", "simplify_px": "99"}
        )
        self.assertEqual(clean, {"elevation_column": "ELEV", "min_scale": 0, "simplify_px": 10.0})
        self.assertEqual(
            win.sanitize_topo_settings({"min_scale": "x", "simplify_px": None}),
            {"min_scale": 0, "simplify_px": 0.0},
        )


class TestLargeDataWiring(unittest.TestCase):
    """Source-level checks (CI runs without QGIS)."""

    def test_provider_refuses_invalid_window(self):
        src = _read("providers/sf_vector_data_provider.py")
        self.assertIn("validate_window(self._window)", src)
        self.assertIn('"filter", "window"', src)

    def test_iterator_pushes_window_down_and_keys_the_cache(self):
        src = _read("providers/sf_feature_iterator.py")
        self.assertIn("window_sql_clause(", src)
        self.assertIn("{filter_geom_clause}{window_clause}", src)
        self.assertIn("|win={window}", src)

    def test_metadata_provider_encodes_window(self):
        src = _read("providers/sf_metadata_provider.py")
        self.assertIn("encode_window(window)", src)

    def test_convert_task_writes_window_and_topo(self):
        src = _read("tasks/sf_convert_column_to_layer_task.py")
        self.assertIn("window={encode_window(self.window)}", src)
        self.assertIn("apply_topo_settings(layer, self.topo_settings)", src)

    def test_data_item_offers_window_dialog_for_extent_mode(self):
        src = _read("entities/sf_data_item.py")
        self.assertIn("_ask_window_options", src)
        self.assertIn("SFWindowCacheTask", src)
        self.assertIn("build_binning_sql", src)

    def test_cache_uses_gpkg_spatial_index_and_temporal_helper(self):
        src = _read("local_grid/large_data/window_cache.py")
        self.assertIn("SPATIAL_INDEX=YES", src)
        self.assertIn("apply_temporal_field", src)
        self.assertIn("evict_old_cache_files", src)

    def test_live_window_sets_temporal_and_cache_refresh(self):
        convert = _read("tasks/sf_convert_column_to_layer_task.py")
        self.assertIn("apply_temporal_field", convert)
        data_item = _read("entities/sf_data_item.py")
        self.assertIn("refresh=bool(options.get(\"refresh\"))", data_item)
        dialog = _read("dialogs/sf_window_dialog.py")
        self.assertIn("PLAIN_LOAD_CONFIRMATION", dialog)
        self.assertIn("refresh_cache", dialog)

    def test_convert_task_warns_about_live_window_row_cap(self):
        src = _read("tasks/sf_convert_column_to_layer_task.py")
        self.assertIn("live_window_notice", src)
        self.assertIn("live_window_notice(self.window)", src)



class TestPlainLoadAndEviction(unittest.TestCase):
    def test_plain_load_needs_confirmation(self):
        self.assertTrue(win.plain_load_needs_confirmation(True))
        self.assertFalse(win.plain_load_needs_confirmation(False))
        self.assertIn("no time window", win.PLAIN_LOAD_CONFIRMATION.lower())

    def test_cache_eviction_by_age_and_size(self):
        now = 1_000_000.0
        files = [
            {"path": "/a.gpkg", "size": 100, "mtime": now - 40 * 86400},
            {"path": "/b.gpkg", "size": 80, "mtime": now - 1 * 86400},
            {"path": "/c.gpkg", "size": 50, "mtime": now - 2 * 86400},
        ]
        # age: a is too old
        victims = win.select_cache_evictions(
            files, max_bytes=10_000, max_age_days=30, now=now
        )
        self.assertEqual(victims, ["/a.gpkg"])
        # size: with tiny cap, oldest of remaining go first after age filter
        victims = win.select_cache_evictions(
            files, max_bytes=60, max_age_days=30, now=now
        )
        # a by age; then c then b by oldest-first until under 60 bytes
        self.assertEqual(victims, ["/a.gpkg", "/c.gpkg", "/b.gpkg"])
        victims = win.select_cache_evictions(
            files, max_bytes=100, max_age_days=30, now=now
        )
        self.assertEqual(victims, ["/a.gpkg", "/c.gpkg"])


class TestAgentSession(unittest.TestCase):
    def test_group_and_dedupe(self):
        from local_grid.agent.session import (
            conversation_group_name,
            layer_ids_to_replace,
            record_added,
            should_skip_duplicate,
        )

        self.assertEqual(conversation_group_name("hello world"), "Agent: hello world")
        self.assertFalse(should_skip_duplicate("", ["x"]))
        self.assertTrue(should_skip_duplicate("q1", ["q1"]))
        added = set()
        by_id = {}
        record_added("q1", ["layer-a"], added, by_id)
        self.assertEqual(added, {"q1"})
        self.assertEqual(layer_ids_to_replace("q1", by_id), ["layer-a"])


def _load_plugin_package():
    """Import the repo as a package so relative imports work (QGIS tests)."""
    name = "sf_plugin_under_test"
    if name in sys.modules:
        return name
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return name


@unittest.skipUnless(_HAS_QGIS, "PyQGIS not available")
class TestWithQgis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QgsApplication([], False)
        cls.app.initQgis()
        cls.pkg = _load_plugin_package()

    @classmethod
    def tearDownClass(cls):
        cls.app.exitQgis()

    def _mod(self, rel: str):
        return importlib.import_module(f"{self.pkg}.{rel}")

    def test_z_survives_wkb_roundtrip(self):
        """B0: the iterator builds geometries with ``QgsGeometry.fromWkb`` and
        keeps whatever dimensions Snowflake's ``ST_ASWKB`` returns."""
        from qgis.core import QgsGeometry

        for wkt in ("LINESTRING Z (0 0 1, 10 10 5)", "POINT Z (1 2 3)"):
            source = QgsGeometry.fromWkt(wkt)
            restored = QgsGeometry()
            restored.fromWkb(source.asWkb())
            self.assertTrue(restored.constGet().is3D(), wkt)
            self.assertEqual(restored.asWkt(), source.asWkt())
        point = QgsGeometry()
        point.fromWkb(QgsGeometry.fromWkt("POINT Z (1 2 3)").asWkb())
        self.assertEqual(point.constGet().z(), 3.0)

    def test_gpkg_cache_roundtrip_with_index_and_temporal(self):
        from datetime import datetime
        from decimal import Decimal

        from qgis.core import QgsProject, QgsWkbTypes
        from qgis.PyQt.QtCore import QMetaType

        cache = self._mod("local_grid.large_data.window_cache")
        columns = [
            ("TRUCK", 2, None, {"name": "TEXT", "qvariant_type": QMetaType.Type.QString}),
            ("TS", 8, None, {"name": "TIMESTAMP_NTZ", "qvariant_type": QMetaType.Type.QDateTime}),
            ("SPEED", 0, 2, {"name": "FIXED", "qvariant_type": QMetaType.Type.Double}),
            ("GEOM", 15, None, {"name": "GEOMETRY", "qvariant_type": QMetaType.Type.QString}),
            (cache.WKB_COLUMN, 11, None, {"name": "BINARY", "qvariant_type": QMetaType.Type.QString}),
        ]
        from qgis.core import QgsGeometry

        rows = [
            ("T1", datetime(2026, 1, 5, 6, 0, 0), Decimal("12.5"), "{}",
             bytes(QgsGeometry.fromWkt("POINT(100 200)").asWkb())),
            ("T2", datetime(2026, 1, 5, 7, 0, 0), Decimal("3.25"), "{}",
             bytes(QgsGeometry.fromWkt("POINT(300 400)").asWkb())),
        ]
        memory = cache.build_memory_layer("conn", "PINGS", "Point", 0, columns, rows)
        self.assertEqual(memory.featureCount(), 2)
        self.assertEqual([f.name() for f in memory.fields()], ["TRUCK", "TS", "SPEED"])
        self.assertEqual(memory.wkbType(), QgsWkbTypes.Type.Point)

        with tempfile.TemporaryDirectory() as tmp:
            path = str(pathlib.Path(tmp) / "pings.gpkg")
            cache.write_geopackage(memory, path, "PINGS")
            layer = cache.open_cached_layer(
                "conn", path, "PINGS", "PINGS cache", 0, GPS
            )
            self.assertTrue(layer.isValid())
            self.assertEqual(layer.featureCount(), 2)
            self.assertTrue(layer.temporalProperties().isActive())
            self.assertEqual(layer.temporalProperties().startField(), "TS")
            self.assertEqual(
                sorted(f["SPEED"] for f in layer.getFeatures()), [3.25, 12.5]
            )
            # Spatial index (rtree) is created by SPATIAL_INDEX=YES.
            import sqlite3

            con = sqlite3.connect(path)
            try:
                names = {r[0] for r in con.execute("select name from sqlite_master")}
            finally:
                con.close()
            self.assertTrue(any(n.startswith("rtree_PINGS") for n in names), names)
            del layer
        QgsProject.instance().clear()

    def test_apply_temporal_field_rejects_unknown_field(self):
        from qgis.core import QgsVectorLayer

        temporal = importlib.import_module(f"{self.pkg}.sf_temporal_support")
        layer = QgsVectorLayer("Point?field=TS:datetime", "p", "memory")
        self.assertFalse(temporal.apply_temporal_field(layer, "NOPE"))
        self.assertTrue(temporal.apply_temporal_field(layer, "TS"))
        self.assertTrue(layer.temporalProperties().isActive())

    def test_cache_limits_default_size_cap_is_not_overflowed(self):
        """The 2 GiB default must not wrap to a negative 32-bit int, which
        ``select_cache_evictions`` would treat as "no size cap"."""
        cache = self._mod("local_grid.large_data.window_cache")
        max_bytes, _max_age = cache.cache_limits()
        self.assertGreater(max_bytes, 0)

    def test_evict_deletes_aged_cache_file(self):
        import os
        import time

        cache = self._mod("local_grid.large_data.window_cache")
        with tempfile.TemporaryDirectory() as tmp:
            aged = pathlib.Path(tmp) / "old.gpkg"
            aged.write_bytes(b"x" * 10)
            old_mtime = time.time() - 40 * 86400
            os.utime(aged, (old_mtime, old_mtime))
            fresh = pathlib.Path(tmp) / "new.gpkg"
            fresh.write_bytes(b"y" * 10)
            # override settings via writing defaults already large; use select path
            from local_grid.large_data import window as win_mod

            victims = win_mod.select_cache_evictions(
                cache.list_cache_file_stats(tmp),
                max_bytes=10_000,
                max_age_days=30,
            )
            self.assertEqual(victims, [str(aged)])
            for path in victims:
                os.remove(path)
            self.assertFalse(aged.exists())
            self.assertTrue(fresh.exists())

    def test_topo_settings_apply(self):
        from qgis.core import QgsVectorLayer

        topo = self._mod("local_grid.large_data.topo_style")
        layer = QgsVectorLayer("LineString?field=ELEV:double", "topo", "memory")
        topo.apply_topo_settings(
            layer,
            win.sanitize_topo_settings(
                {"elevation_column": "ELEV", "min_scale": 5000, "simplify_px": 2}
            ),
        )
        self.assertTrue(layer.hasScaleBasedVisibility())
        self.assertEqual(layer.minimumScale(), 5000.0)
        self.assertEqual(layer.maximumScale(), 0.0)
        self.assertEqual(layer.simplifyMethod().threshold(), 2.0)
        self.assertTrue(layer.labelsEnabled())
        self.assertEqual(layer.labeling().settings().fieldName, "ELEV")


if __name__ == "__main__":
    unittest.main()
