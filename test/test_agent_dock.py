"""Tests for the Snowflake Agent dock helpers (mine maps, batch 2).

Pure tests run without QGIS (as in CI). Tests that need PyQGIS are skipped
when ``qgis`` cannot be imported; run them with the QGIS Python interpreter.

Fixture JSON follows the Cortex Agents Run API documentation (non-streaming
response, ``tool_result`` / ``table`` / ``map`` content items, thread
metadata) and ``DATA_AGENT_RUN`` (thread follow-up via ``assistant_message_id``).
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_grid.agent import layer_sql, response_parser, style_spec  # noqa: E402

try:
    from qgis.core import QgsApplication

    _HAS_QGIS = True
except Exception:  # pragma: no cover - CI has no QGIS
    _HAS_QGIS = False


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


SQL = 'SELECT "X", "Y", "TRUCK" FROM PIT.PINGS WHERE "TS" > \'2026-01-01\''

RESPONSE = {
    "role": "assistant",
    "content": [
        {"type": "thinking", "thinking": {"text": "planning"}},
        {
            "type": "tool_use",
            "tool_use": {
                "tool_use_id": "tu1",
                "name": "system_execute_sql",
                "type": "system_execute_sql",
                "input": {"sql": SQL},
            },
        },
        {
            "type": "tool_result",
            "tool_result": {
                "tool_use_id": "tu1",
                "name": "system_execute_sql",
                "status": "success",
                "content": [
                    {
                        "type": "json",
                        "json": {
                            "query_id": "q-1",
                            "sql": SQL,
                            "result_set": {
                                "statementHandle": "q-1",
                                "resultSetMetaData": {
                                    "numRows": 5000,
                                    "partition": 0,
                                    "format": "jsonv2",
                                    "rowType": [
                                        {"name": "X", "type": "real"},
                                        {"name": "Y", "type": "real"},
                                        {"name": "TRUCK", "type": "text"},
                                    ],
                                },
                                "data": [["1.0", "2.0", "T1"], ["3.0", "4.0", "T2"]],
                            },
                        },
                    }
                ],
            },
        },
        {"type": "text", "text": "Two trucks were active."},
        {
            "type": "map",
            "map": {
                "tool_use_id": "tu1",
                "map_spec": json.dumps(
                    {
                        "version": 1,
                        "layer": {
                            "type": "latlon",
                            "encoding": {
                                "latColumn": "LAT",
                                "lonColumn": "LON",
                                "colorColumn": "TRUCK",
                            },
                        },
                    }
                ),
            },
        },
    ],
    "warnings": [{"code": "399569", "message": "TOOL_NOT_ACCESSIBLE: Search1"}],
    "metadata": {"thread_id": 4264, "assistant_message_id": 83473},
}


class TestResponseParser(unittest.TestCase):
    def test_text_card_map_and_thread(self):
        parsed = response_parser.parse_agent_response(json.dumps(RESPONSE))
        self.assertEqual(parsed.text, "Two trucks were active.")
        self.assertEqual(parsed.thread_id, 4264)
        self.assertEqual(parsed.assistant_message_id, 83473)
        self.assertEqual(parsed.warnings, ["TOOL_NOT_ACCESSIBLE: Search1"])
        self.assertEqual(len(parsed.cards), 1)
        card = parsed.cards[0]
        self.assertEqual(card.sql, SQL)
        self.assertEqual(card.query_id, "q-1")
        self.assertEqual([c["name"] for c in card.columns], ["X", "Y", "TRUCK"])
        self.assertEqual(len(parsed.maps), 1)
        self.assertEqual(parsed.maps[0].map_spec["layer"]["type"], "latlon")

    def test_truncation_from_row_counts(self):
        card = response_parser.parse_agent_response(RESPONSE).cards[0]
        self.assertEqual(card.row_count, 5000)
        self.assertEqual(card.rows_returned, 2)
        self.assertTrue(card.truncated)
        self.assertIn("5000 rows reported, 2 returned", response_parser.describe_card(card))
        self.assertIn("q-1", response_parser.describe_card(card))
        self.assertTrue(response_parser.truncation_warning(card))

    def test_complete_result_is_not_truncated(self):
        raw = json.loads(json.dumps(RESPONSE))
        meta = raw["content"][2]["tool_result"]["content"][0]["json"]["result_set"][
            "resultSetMetaData"
        ]
        meta["numRows"] = 2
        card = response_parser.parse_agent_response(raw).cards[0]
        self.assertFalse(card.truncated)
        self.assertEqual(response_parser.truncation_warning(card), "")
        self.assertIn("2 row(s)", response_parser.describe_card(card))

    def test_result_set_truncated_flag(self):
        raw = json.loads(json.dumps(RESPONSE))
        block = raw["content"][2]["tool_result"]["content"][0]["json"]
        block["result_set"]["resultSetMetaData"]["numRows"] = 2
        block["result_set_truncated"] = True
        self.assertTrue(response_parser.parse_agent_response(raw).cards[0].truncated)

    def test_table_item_merges_by_query_id(self):
        raw = json.loads(json.dumps(RESPONSE))
        raw["content"].append(
            {
                "type": "table",
                "table": {
                    "query_id": "q-1",
                    "title": "Pings",
                    "result_set": {
                        "resultSetMetaData": {"numRows": 5000, "rowType": []},
                        "data": [],
                    },
                },
            }
        )
        parsed = response_parser.parse_agent_response(raw)
        self.assertEqual(len(parsed.cards), 1)
        self.assertEqual(parsed.cards[0].title, "Pings")

    def test_table_without_sql_cannot_be_added(self):
        raw = {
            "content": [
                {
                    "type": "table",
                    "table": {
                        "query_id": "q-9",
                        "result_set": {"resultSetMetaData": {}, "data": [["a"]]},
                    },
                }
            ]
        }
        card = response_parser.parse_agent_response(raw).cards[0]
        self.assertFalse(card.can_add_to_map)

    def test_sql_from_tool_use_when_result_lacks_it(self):
        raw = json.loads(json.dumps(RESPONSE))
        del raw["content"][2]["tool_result"]["content"][0]["json"]["sql"]
        self.assertEqual(response_parser.parse_agent_response(raw).cards[0].sql, SQL)

    def test_executed_sql_wins_over_tool_use_sql(self):
        # Cortex Analyst agents send a shorthand statement (``FROM __holes``) in
        # tool_use and the runnable ``WITH __holes AS (...)`` in the result.
        raw = json.loads(json.dumps(RESPONSE))
        raw["content"][1]["tool_use"]["input"]["sql"] = "SELECT x FROM __alias"
        parsed = response_parser.parse_agent_response(raw)
        self.assertEqual(parsed.cards[0].sql, SQL)

    def test_failed_tool_result_warns(self):
        raw = json.loads(json.dumps(RESPONSE))
        raw["content"][2]["tool_result"]["status"] = "error"
        parsed = response_parser.parse_agent_response(raw)
        self.assertTrue(any("status error" in w for w in parsed.warnings))

    def test_bad_input_sets_error(self):
        self.assertTrue(response_parser.parse_agent_response("{nope").error)
        self.assertTrue(response_parser.parse_agent_response("[1]").error)
        err = response_parser.parse_agent_response({"message": "denied"})
        self.assertEqual(err.error, "denied")

    def test_unreadable_map_warns(self):
        raw = {"content": [{"type": "map", "map": {"map_spec": "{bad"}}]}
        parsed = response_parser.parse_agent_response(raw)
        self.assertEqual(parsed.maps, [])
        self.assertTrue(parsed.warnings)

    def test_request_body_threads(self):
        first = json.loads(response_parser.build_request_body("hi"))
        self.assertNotIn("thread_id", first)
        self.assertIs(first["stream"], False)
        follow = json.loads(response_parser.build_request_body("more", 4264, 83473))
        self.assertEqual(follow["thread_id"], 4264)
        self.assertEqual(follow["parent_message_id"], 83473)
        self.assertEqual(follow["messages"][0]["content"][0]["text"], "more")

    def test_show_agents(self):
        agents = response_parser.parse_show_agents(
            ["created_on", "name", "database_name", "schema_name", "comment"],
            [("t", "Pit Agent", "MINE", "OPS", "c"), ("t", None, "MINE", "OPS", "")],
        )
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents[0].qualified_name, 'MINE.OPS."Pit Agent"')
        self.assertEqual(response_parser.parse_show_agents(["x"], [("a",)]), [])


COLUMNS = [
    {"name": "TRUCK", "type": "TEXT"},
    {"name": "X", "type": "REAL"},
    {"name": "Y", "type": "REAL"},
]


class TestCoordinateDetection(unittest.TestCase):
    def test_xy_pair(self):
        found = layer_sql.detect_coordinate_columns(COLUMNS)
        self.assertEqual(found, [layer_sql.CoordinateColumns("xy", "X", "Y")])

    def test_easting_northing_and_prefix(self):
        cols = [
            {"name": "easting", "type": "FIXED"},
            {"name": "northing", "type": "FIXED"},
            {"name": "GPS_X", "type": "REAL"},
            {"name": "GPS_Y", "type": "REAL"},
        ]
        pairs = layer_sql.detect_coordinate_columns(cols)
        self.assertEqual(
            [(p.x, p.y) for p in pairs], [("easting", "northing"), ("GPS_X", "GPS_Y")]
        )

    def test_lonlat_and_listed_after_xy(self):
        cols = COLUMNS + [
            {"name": "LON", "type": "REAL"},
            {"name": "LAT", "type": "REAL"},
        ]
        kinds = [p.kind for p in layer_sql.detect_coordinate_columns(cols)]
        self.assertEqual(kinds, ["xy", "lonlat"])

    def test_text_columns_are_not_coordinates(self):
        cols = [{"name": "X", "type": "TEXT"}, {"name": "Y", "type": "TEXT"}]
        self.assertEqual(layer_sql.detect_coordinate_columns(cols), [])

    def test_geometry_column(self):
        cols = COLUMNS + [{"name": "GEOM", "type": "GEOMETRY"}]
        self.assertEqual(layer_sql.geometry_column(cols)["name"], "GEOM")
        self.assertIsNone(layer_sql.geometry_column(COLUMNS))


class TestLayerSql(unittest.TestCase):
    def test_row_cap_wraps_and_strips_semicolon(self):
        self.assertEqual(
            layer_sql.wrap_row_cap("SELECT 1;", 10), "SELECT * FROM (SELECT 1) LIMIT 10"
        )

    def test_native_geometry_is_capped_only(self):
        cols = COLUMNS + [{"name": "GEOM", "type": "GEOMETRY"}]
        prepared = layer_sql.prepare_layer_sql(SQL, cols)
        self.assertEqual(prepared.geom_column, "GEOM")
        self.assertEqual(prepared.geo_column_type, "GEOMETRY")
        self.assertTrue(prepared.sql.endswith(f"LIMIT {layer_sql.AGENT_LAYER_ROW_CAP}"))

    def test_xy_uses_mine_grid_srid(self):
        coords = layer_sql.detect_coordinate_columns(COLUMNS)[0]
        prepared = layer_sql.prepare_layer_sql(SQL, COLUMNS, coords, srid=0)
        self.assertIn('ST_SETSRID(ST_MAKEGEOMPOINT(t."X", t."Y"), 0)', prepared.sql)
        self.assertEqual(prepared.geom_column, "MINE_GRID_POINT")
        self.assertEqual(prepared.geo_column_type, "GEOMETRY")
        self.assertIn('t."X" IS NOT NULL', prepared.sql)
        self.assertIn("LIMIT", prepared.sql)

    def test_lonlat_is_geography_wgs84(self):
        cols = [{"name": "LON", "type": "REAL"}, {"name": "LAT", "type": "REAL"}]
        coords = layer_sql.detect_coordinate_columns(cols)[0]
        prepared = layer_sql.prepare_layer_sql("SELECT * FROM T", cols, coords)
        self.assertIn('ST_MAKEPOINT(t."LON", t."LAT")', prepared.sql)
        self.assertEqual(prepared.geo_column_type, "GEOGRAPHY")
        self.assertIn("does not line up", prepared.note)

    def test_geometry_column_name_avoids_collision(self):
        cols = COLUMNS + [{"name": "MINE_GRID_POINT", "type": "TEXT"}]
        coords = layer_sql.detect_coordinate_columns(cols)[0]
        prepared = layer_sql.prepare_layer_sql("SELECT * FROM T", cols, coords)
        self.assertEqual(prepared.geom_column, "MINE_GRID_POINT_2")

    def test_rejects_writes_and_missing_geometry(self):
        with self.assertRaises(layer_sql.LayerSqlError):
            layer_sql.prepare_layer_sql("DELETE FROM T", COLUMNS)
        with self.assertRaises(layer_sql.LayerSqlError):
            layer_sql.prepare_layer_sql("SELECT 1; DROP TABLE T", COLUMNS)
        with self.assertRaises(layer_sql.LayerSqlError):
            layer_sql.prepare_layer_sql("SELECT 1", [{"name": "A", "type": "TEXT"}])

    def test_cortex_trailer_comment_is_accepted(self):
        # Cortex appends this exact comment and a semicolon to generated SQL.
        sql = "WITH t AS (SELECT 1 AS \"X\", 2 AS \"Y\") SELECT * FROM t /* Generated by Cortex */;"
        coords = layer_sql.detect_coordinate_columns(COLUMNS)[0]
        prepared = layer_sql.prepare_layer_sql(sql, COLUMNS, coords)
        self.assertNotIn("/*", prepared.sql)
        self.assertIn("FROM t)", prepared.sql)

    def test_other_comments_are_still_rejected(self):
        with self.assertRaises(layer_sql.LayerSqlError):
            layer_sql.prepare_layer_sql(
                "SELECT 1 /* hide */ FROM T", COLUMNS, layer_sql.CoordinateColumns("xy", "X", "Y")
            )

    def test_prepared_sql_stays_read_only(self):
        from helpers.sql import sql_statement_is_read_only

        coords = layer_sql.detect_coordinate_columns(COLUMNS)[0]
        prepared = layer_sql.prepare_layer_sql(SQL, COLUMNS, coords, srid=3)
        self.assertTrue(sql_statement_is_read_only(prepared.sql))


class TestStyleSpec(unittest.TestCase):
    def test_validate_accepts_vocabulary(self):
        self.assertEqual(
            style_spec.validate_style_spec({"mode": "single"})["color"],
            style_spec.DEFAULT_COLOR,
        )
        graduated = style_spec.validate_style_spec(
            {"mode": "graduated", "field": "V", "classes": 4}, ["V"]
        )
        self.assertEqual((graduated["classes"], graduated["ramp"]), (4, "viridis"))
        diverging = style_spec.validate_style_spec(
            {"mode": "diverging", "field": "V", "center": "2.5"}
        )
        self.assertEqual((diverging["center"], diverging["ramp"]), (2.5, "rdbu"))

    def test_validate_rejects_free_form_input(self):
        bad = [
            {"mode": "python", "code": "import os"},
            {"mode": "single", "color": "red"},
            {"mode": "categorized"},
            {"mode": "categorized", "field": "NOPE"},
            {"mode": "graduated", "field": "V", "classes": 99},
            {"mode": "graduated", "field": "V", "ramp": "rdbu"},
            {"mode": "diverging", "field": "V", "center": "x"},
            "single",
        ]
        for spec in bad:
            with self.assertRaises(ValueError, msg=str(spec)):
                style_spec.validate_style_spec(spec, ["V"])

    def test_diverging_breaks_are_symmetric_around_center(self):
        edges = style_spec.diverging_breaks(-2.0, 6.0, 1.0, 4)
        self.assertEqual(len(edges), 5)
        self.assertAlmostEqual(edges[0], -4.0)
        self.assertAlmostEqual(edges[-1], 6.0)
        self.assertAlmostEqual(edges[2], 1.0)
        self.assertEqual(len(style_spec.diverging_breaks(1, 1, 1, 3)), 4)

    def test_map_spec_conversion(self):
        spec = RESPONSE["content"][-1]["map"]["map_spec"]
        style = style_spec.style_from_map_spec(spec, ["TRUCK"])
        self.assertEqual(style, {"mode": "categorized", "color": "#3388ff", "field": "TRUCK"})

    def test_map_spec_scales_and_fallback(self):
        def spec(**enc):
            return {"layer": {"encoding": enc}}

        self.assertEqual(
            style_spec.style_from_map_spec(
                spec(colorColumn="V", colorScale="quantile"), ["V"]
            )["mode"],
            "graduated",
        )
        self.assertEqual(
            style_spec.style_from_map_spec(
                spec(colorColumn="V", colorScale="diverging"), ["V"]
            )["mode"],
            "diverging",
        )
        self.assertEqual(
            style_spec.style_from_map_spec(spec(fillColor="#ff0000"))["color"], "#ff0000"
        )
        # Unknown field, garbage and non-dicts all fall back to a single symbol.
        for raw in (spec(colorColumn="GONE"), "{bad", None, 5):
            self.assertEqual(
                style_spec.style_from_map_spec(raw, ["V"]), style_spec.default_style()
            )


class TestAgentWiring(unittest.TestCase):
    """Source-level checks (CI runs without QGIS)."""

    def test_run_task_uses_data_agent_run_with_params(self):
        src = _read("tasks/sf_agent_run_task.py")
        self.assertIn("SNOWFLAKE.CORTEX.DATA_AGENT_RUN(", src)
        self.assertIn("execute_query_with_params", src)
        self.assertIn("SHOW AGENTS IN ACCOUNT", src)
        self.assertIn("LIMIT 0", src)
        self.assertIn('"agent_run"', src)

    def test_probe_task_strips_the_cortex_trailer(self):
        # The agent's card SQL ends in "/* Generated by Cortex */;". Wrapped
        # raw in a subquery that fails to compile, so the probe must go
        # through layer_sql (the same strip the layer SQL uses).
        src = _read("tasks/sf_agent_run_task.py")
        self.assertNotIn("FROM ({self.sql}) LIMIT 0", src)
        self.assertIn("wrap_row_cap(self.sql, 0)", src)
        probe = layer_sql.wrap_row_cap(
            "SELECT 1 AS A /* Generated by Cortex */;", 0
        )
        self.assertEqual(probe, "SELECT * FROM (SELECT 1 AS A) LIMIT 0")

    def test_dock_checks_read_only_and_never_builds_layers_from_rows(self):
        src = _read("local_grid/agent/dock.py")
        self.assertIn("sql_statement_is_read_only", src)
        self.assertIn("prepare_layer_sql", src)
        self.assertIn("SFConvertSQLQueryToLayerTask", src)
        self.assertIn("group_name=self._group_name", src)
        self.assertNotIn("QgsFeature", src)
        self.assertIsNone(re.search(r"(?<![.\w])(exec|eval)\(", src))

    def test_plugin_registers_dock_behind_enable_flag(self):
        src = _read("qgis_snowflake_connector.py")
        self.assertIn("agent.svg", src)
        self.assertIn("self.agent_action.setVisible(local_grid_crs.is_enabled())", src)
        self.assertIn("SFAgentDock", src)
        self.assertTrue((ROOT / "ui" / "images" / "toolbar" / "agent.svg").exists())

    def test_convert_task_supports_groups(self):
        src = _read("tasks/sf_convert_sql_query_to_layer_task.py")
        self.assertIn("group_name: str = \"\"", src)
        self.assertIn("on_layers_added", src)


@unittest.skipUnless(_HAS_QGIS, "PyQGIS not available")
class TestStyleApplyWithQgis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QgsApplication([], False)
        cls.app.initQgis()

    @classmethod
    def tearDownClass(cls):
        cls.app.exitQgis()

    def _layer(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsVectorLayer

        layer = QgsVectorLayer("Point?crs=EPSG:3857&field=V:double&field=T:string", "p", "memory")
        feats = []
        for value, tag in ((-4.0, "a"), (0.0, "b"), (1.0, "a"), (7.0, "c")):
            feat = QgsFeature(layer.fields())
            feat.setGeometry(QgsGeometry.fromWkt("POINT(0 0)"))
            feat.setAttributes([value, tag])
            feats.append(feat)
        layer.dataProvider().addFeatures(feats)
        return layer

    def test_all_four_modes_apply(self):
        from local_grid.agent.style_apply import apply_style_spec

        expected = {
            "single": "singleSymbol",
            "categorized": "categorizedSymbol",
            "graduated": "graduatedSymbol",
            "diverging": "graduatedSymbol",
        }
        specs = {
            "single": {"mode": "single"},
            "categorized": {"mode": "categorized", "field": "T"},
            "graduated": {"mode": "graduated", "field": "V", "classes": 3},
            "diverging": {"mode": "diverging", "field": "V", "classes": 4, "center": 0},
        }
        for mode, spec in specs.items():
            layer = self._layer()
            apply_style_spec(layer, spec)
            self.assertEqual(layer.renderer().type(), expected[mode], mode)

    def test_diverging_neutral_class_sits_on_center(self):
        from local_grid.agent.style_apply import apply_style_spec

        layer = self._layer()
        apply_style_spec(
            layer, {"mode": "diverging", "field": "V", "classes": 4, "center": 1}
        )
        ranges = layer.renderer().ranges()
        self.assertEqual(len(ranges), 4)
        self.assertAlmostEqual(ranges[1].upperValue(), 1.0)
        self.assertAlmostEqual(ranges[2].lowerValue(), 1.0)

    def test_unknown_field_is_rejected(self):
        from local_grid.agent.style_apply import apply_style_spec

        with self.assertRaises(ValueError):
            apply_style_spec(self._layer(), {"mode": "categorized", "field": "NOPE"})


if __name__ == "__main__":
    unittest.main()
