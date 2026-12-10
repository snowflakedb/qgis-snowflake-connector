# -*- coding: utf-8 -*-
"""Live end-to-end regression suite for the Snowflake QGIS plugin.

Runs INSIDE a QGIS session (Python console, ``qgis_process`` Python, or the
QGIS MCP ``execute_code`` tool) against a real Snowflake connection saved in
the plugin. It is NOT collected by CI (the file name does not start with
``test_``); pure-Python tests stay in ``test/test_*.py``.

Tiers (each is a ``unittest.TestCase`` class):

1. ``TestPluginInstall``   - no Snowflake needed: plugin is loaded (not the
   dependency stub), dependency versions, provider / algorithm / UI registration.
2. ``TestLiveReadOnly``    - read-only queries: connection, metadata, layers
   (GEOGRAPHY / GEOMETRY / attribute-only / SQL / extent_mode), filters,
   selection, Processing (Execute SQL, Import, Extract by location).
3. ``TestLiveWrite``       - OPT-IN (``write=True``). Creates a scratch schema
   ``QGIS_E2E_<ts>_<rand>`` in the connection's database, exercises Export
   (GEOGRAPHY, GEOMETRY, special strings, H3), editing, Buffer, H3 index,
   Spatial join, Extract by location, same-table guard, then DROPs the schema.
4. ``TestLiveCortex``      - OPT-IN (``cortex=True``). Spends Cortex credits.

Configuration (``CONFIG`` dict or environment variables):

    SF_E2E_CONNECTION  saved plugin connection name (required)
    SF_E2E_SCHEMA / SF_E2E_TABLE / SF_E2E_GEO_COLUMN
                       optional: pin the read-only geo table (else auto-discovered:
                       smallest non-empty base table with a GEOGRAPHY column)
    SF_E2E_WRITE=1     enable the write tier
    SF_E2E_CORTEX=1    enable the Cortex tier

Run from the QGIS Python console::

    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "e2e_regression", "/path/to/repo/test/e2e_regression.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m.CONFIG.update(connection="MY_CONN", write=False)
    m.run()          # returns the unittest result; prints a summary

The suite patches the trusted-action consent prompt (the test acts as the
user); it never deletes anything outside its own scratch schema.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

try:
    from qgis.core import (
        Qgis,
        QgsApplication,
        QgsCoordinateReferenceSystem,
        QgsExpression,
        QgsFeature,
        QgsFeatureRequest,
        QgsFeedback,
        QgsField,
        QgsGeometry,
        QgsLocatorContext,
        QgsMapRendererParallelJob,
        QgsMapSettings,
        QgsPointXY,
        QgsProcessingException,
        QgsProject,
        QgsProviderRegistry,
        QgsRectangle,
        QgsVectorDataProvider,
        QgsVectorLayer,
        QgsWkbTypes,
    )
    from qgis.PyQt.QtCore import QDate, QSize, QVariant
    import processing
except ImportError as exc:  # not inside QGIS
    raise unittest.SkipTest(f"e2e_regression needs a running QGIS: {exc}")

PLUGIN = "qgis-snowflake-connector"

CONFIG = {
    "connection": os.environ.get("SF_E2E_CONNECTION", ""),
    "schema": os.environ.get("SF_E2E_SCHEMA", ""),
    "table": os.environ.get("SF_E2E_TABLE", ""),
    "geo_column": os.environ.get("SF_E2E_GEO_COLUMN", ""),
    "write": os.environ.get("SF_E2E_WRITE", "") == "1",
    "cortex": os.environ.get("SF_E2E_CORTEX", "") == "1",
}

STATE: dict = {}
_patches: list = []


# --------------------------------------------------------------------------- helpers


def pm(name: str):
    """Import a module of the installed plugin."""
    return importlib.import_module(f"{PLUGIN}.{name}")


def conn() -> str:
    return CONFIG["connection"]


def sql(query: str, schema: str = None):
    """Run *query* through the plugin's connection manager; return rows."""
    mgr = pm("managers.sf_connection_manager").SFConnectionManager.get_instance()
    if mgr.get_connection(conn()) is None:
        mgr.connect(conn(), pm("helpers.utils").get_auth_information(conn()))
    ctx = {"schema_name": schema} if schema else None
    cur = mgr.execute_query(conn(), query, context_information=ctx)
    try:
        return cur.fetchall()
    finally:
        cur.close()


def sql_scalar(query: str, schema: str = None):
    rows = sql(query, schema)
    return rows[0][0] if rows else None


def layer_uri(schema, table, geom_col, geom_type, geo_col_type, srid=4326, pk="", extra=""):
    return (
        f"connection_name={conn()} sql_query= schema_name={schema} "
        f"table_name={table} srid={srid} geom_column={geom_col} "
        f"geometry_type={geom_type} geo_column_type={geo_col_type} "
        f"primary_key={pk}{(' ' + extra) if extra else ''}"
    )


def snowflake_layer(uri: str, name: str = "e2e") -> QgsVectorLayer:
    return QgsVectorLayer(uri, name, "snowflakedb")


def processing_run(alg: str, params: dict):
    return processing.run(alg, params)


def make_points(n=20, name="e2e_points", names=None) -> QgsVectorLayer:
    """Memory point layer in EPSG:4326: x = i*0.01, y = 0.5 (uppercase fields)."""
    lyr = QgsVectorLayer(
        "Point?crs=epsg:4326&field=ID:integer&field=NAME:string"
        "&field=VAL:double&field=FLAG:boolean&field=D:date",
        name,
        "memory",
    )
    feats = []
    for i in range(n):
        f = QgsFeature(lyr.fields())
        nm = names[i] if names is not None else f"name_{i}"
        f.setAttributes([i + 1, nm, (i + 1) * 1.5, i % 2 == 0, QDate(2024, 1, 1 + i % 28)])
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i * 0.01, 0.5)))
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    return lyr


def make_polygons(rects, crs="epsg:4326", name="e2e_polys") -> QgsVectorLayer:
    lyr = QgsVectorLayer(f"Polygon?crs={crs}&field=ID:integer&field=LABEL:string", name, "memory")
    feats = []
    for i, r in enumerate(rects):
        f = QgsFeature(lyr.fields())
        f.setAttributes([i + 1, f"area_{i}"])
        f.setGeometry(QgsGeometry.fromRect(QgsRectangle(*r)))
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    return lyr


def export_layer(layer, schema, table, geom_col="GEOM"):
    return processing_run(
        "snowflake:Export to Snowflake",
        {
            "INPUT": layer,
            "CONNECTION_DYN_CB": json.dumps([conn(), STATE["database"], schema, table]),
            "GEOMETRY_COLUMN": geom_col,
        },
    )


def column_type(schema, table, column):
    return sql_scalar(
        "SELECT DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE "
        f"TABLE_SCHEMA = '{schema}' AND TABLE_NAME = '{table}' AND COLUMN_NAME = '{column}'"
    )


def feats(layer, limit=None, rect=None):
    req = QgsFeatureRequest()
    if limit:
        req.setLimit(limit)
    if rect is not None:
        req.setFilterRect(rect)
    return list(layer.getFeatures(req))


def deny_consent():
    """Play a user who answers No to the trusted-action prompt."""
    return mock.patch.object(
        pm("helpers.trust_policy"), "require_trusted_action_consent", return_value=False
    )


def run_layer_task(task):
    """Drive a layer-producing QgsTask synchronously; return (ok, layers it added)."""
    before = set(QgsProject.instance().mapLayers())
    ok = task.run()
    task.finished(ok)
    added = [lyr for lid, lyr in QgsProject.instance().mapLayers().items() if lid not in before]
    return ok, added


def remove_layers(layers):
    QgsProject.instance().removeMapLayers([lyr.id() for lyr in layers])


def string_field(name):
    try:
        from qgis.PyQt.QtCore import QMetaType
        return QgsField(name, QMetaType.Type.QString)
    except (ImportError, AttributeError, TypeError):
        return QgsField(name, QVariant.String)


# --------------------------------------------------------------------------- module setup


def setUpModule():
    """Idempotent: ``run()`` calls it directly (the module may not be in sys.modules)."""
    if STATE.get("_ready"):
        return
    STATE["_ready"] = True
    # The consent prompt is a modal QMessageBox in the GUI; the suite plays the user.
    # (the plugin folder name has a hyphen, so mock.patch("a.b") strings cannot resolve it)
    p = mock.patch.object(
        pm("helpers.trust_policy"), "require_trusted_action_consent", return_value=True
    )
    p.start()
    _patches.append(p)

    if not conn():
        return  # TestPluginInstall still runs; connection tiers skip themselves.
    utils = pm("helpers.utils")
    if not utils.connection_settings_exist(conn()):
        STATE["error"] = f"connection '{conn()}' is not saved in the plugin"
        return
    auth = utils.get_auth_information(conn())
    STATE["database"] = auth["database"]
    try:
        STATE["version"] = sql_scalar("SELECT CURRENT_VERSION()")
    except Exception as exc:  # e.g. MFA / network
        STATE["error"] = f"cannot connect: {exc}"
        return
    _discover()


def tearDownModule():
    if not STATE.get("_ready") or STATE.get("keep_scratch"):
        return  # batch mode: unittest calls this itself when the module is in sys.modules
    STATE.clear()
    for p in _patches:
        p.stop()
    _patches.clear()
    for lyr in list(QgsProject.instance().mapLayers().values()):
        if lyr.name().startswith("e2e"):
            QgsProject.instance().removeMapLayer(lyr.id())


def _discover():
    """Pick small read-only test tables (GEOGRAPHY always, GEOMETRY if any)."""
    db = pm("helpers.data_base")
    if CONFIG["table"]:
        pinned = [(CONFIG["schema"] or "PUBLIC", CONFIG["table"], CONFIG["geo_column"], "GEOGRAPHY")]
        candidates = {"GEOGRAPHY": pinned}
    else:
        rows = sql(
            "SELECT c.TABLE_SCHEMA, c.TABLE_NAME, c.COLUMN_NAME, c.DATA_TYPE, t.ROW_COUNT "
            "FROM INFORMATION_SCHEMA.COLUMNS c JOIN INFORMATION_SCHEMA.TABLES t "
            "ON c.TABLE_SCHEMA = t.TABLE_SCHEMA AND c.TABLE_NAME = t.TABLE_NAME "
            "WHERE c.DATA_TYPE IN ('GEOGRAPHY', 'GEOMETRY') "
            "AND c.TABLE_SCHEMA <> 'INFORMATION_SCHEMA' "
            "AND t.TABLE_TYPE = 'BASE TABLE' AND t.ROW_COUNT > 0 "
            "ORDER BY t.ROW_COUNT LIMIT 40"
        )
        candidates = {"GEOGRAPHY": [], "GEOMETRY": []}
        for schema, table, col, dtype, count in rows:
            candidates[dtype].append((schema, table, col, dtype))
    for dtype, items in candidates.items():
        for schema, table, col, _ in items:
            ctx = {
                "connection_name": conn(),
                "database_name": STATE["database"],
                "schema_name": schema,
                "table_name": table,
            }
            try:
                types = db.get_type_from_table_geo_column(col, table, ctx)
                srid = db.get_srid_from_table_geo_column(col, table, ctx)
            except Exception:
                continue
            if len(types) == 1 and srid:
                STATE[dtype] = {
                    "schema": schema, "table": table, "col": col,
                    "gtype": types[0], "srid": srid,
                }
                break
    # Row count of the chosen GEOGRAPHY table (for limit-sensitive asserts).
    g = STATE.get("GEOGRAPHY")
    if g:
        g["rows"] = sql_scalar(f'SELECT COUNT(*) FROM "{g["schema"]}"."{g["table"]}"')


def _need_conn(testcase):
    if not conn():
        raise unittest.SkipTest("set CONFIG['connection'] / SF_E2E_CONNECTION")
    if STATE.get("error"):
        raise unittest.SkipTest(STATE["error"])


def _need_geo(testcase, dtype="GEOGRAPHY"):
    _need_conn(testcase)
    if dtype not in STATE:
        raise unittest.SkipTest(f"no {dtype} table with a single geometry type found")
    return STATE[dtype]


def _geo_layer(dtype="GEOGRAPHY", extra="", name="e2e_geo"):
    g = STATE[dtype]
    uri = layer_uri(g["schema"], g["table"], g["col"], g["gtype"], dtype, g["srid"], extra=extra)
    return snowflake_layer(uri, name)


# --------------------------------------------------------------------------- tier 1


class TestPluginInstall(unittest.TestCase):
    """Plugin is installed, loaded for real, and registered with QGIS."""

    def test_plugin_active_and_not_stub(self):
        from qgis.utils import active_plugins, plugins

        self.assertIn(PLUGIN, active_plugins)
        self.assertEqual(type(plugins[PLUGIN]).__name__, "QGISSnowflakeConnectorPlugin")

    def test_dependency_versions(self):
        utils = pm("helpers.utils")
        status, detail = utils.snowflake_connector_dependency_status()
        self.assertEqual(status, "ok", f"{status} {detail}")
        import importlib.metadata as md

        for dist in ("cryptography", "pyOpenSSL"):
            self.assertTrue(md.version(dist))
        import OpenSSL  # noqa: F401  (GEN_EMAIL regression: import must not raise)
        import snowflake.connector  # noqa: F401

    def test_metadata_version_matches_installed(self):
        from qgis.utils import pluginMetadata

        self.assertRegex(pluginMetadata(PLUGIN, "version"), r"^\d+\.\d+\.\d+")

    def test_data_provider_registered(self):
        self.assertIn("snowflakedb", QgsProviderRegistry.instance().providerList())

    def test_processing_algorithms_registered(self):
        reg = QgsApplication.processingRegistry()
        expected = {
            "snowflake:Export to Snowflake", "snowflake:importfromsnowflake",
            "snowflake:executesql", "snowflake:extractbylocation",
            "snowflake:spatialjoin", "snowflake:buffertable", "snowflake:h3index",
        }
        have = {a.id() for p in reg.providers() if p.id() == "snowflake" for a in p.algorithms()}
        self.assertTrue(expected <= have, f"missing: {expected - have}")

    def test_browser_and_source_select_providers(self):
        names = [p.name().lower() for p in QgsApplication.dataItemProviderRegistry().providers()]
        self.assertTrue(any("snowflake" in n for n in names), names)
        from qgis.gui import QgsGui

        # providerKey() is "mssp"; the visible tab label comes from text().
        sel = [p.text().lower() for p in QgsGui.sourceSelectProviderRegistry().providers()]
        self.assertTrue(any("snowflake" in n for n in sel), sel)

    def test_ui_actions_present(self):
        try:
            from qgis.PyQt.QtGui import QAction
        except ImportError:
            from qgis.PyQt.QtWidgets import QAction
        from qgis.utils import iface

        texts = [a.text() for a in iface.mainWindow().findChildren(QAction)]
        self.assertTrue(any("Snowflake" in t for t in texts))
        if pm("helpers.utils").show_cortex_tools_enabled():
            self.assertTrue(any("Ask Snowflake" in t for t in texts), "Ask Snowflake action")
            self.assertTrue(any("Map brief" in t for t in texts), "Map brief action")

    def test_invalid_uri_does_not_crash(self):
        lyr = snowflake_layer(
            "connection_name=__no_such_connection__ sql_query= schema_name=PUBLIC "
            "table_name=X srid=4326 geom_column=G geometry_type=Point "
            "geo_column_type=GEOGRAPHY primary_key=",
            "e2e_invalid",
        )
        self.assertFalse(lyr.isValid())

    def test_deps_message_names_resolved_command(self):
        msg = pm("helpers.utils").snowflake_connector_dependency_message("missing", None)
        self.assertIn("pip install", msg)
        self.assertIn(">=4.7.2", msg)


class TestLiveReadOnly(unittest.TestCase):
    """Read-only behaviour against the real account."""

    @classmethod
    def setUpClass(cls):
        _need_conn(cls)

    # -- connection / metadata
    def test_connection_select(self):
        self.assertTrue(STATE["version"])

    def test_query_tag_is_json(self):
        rows = sql("SHOW PARAMETERS LIKE 'QUERY_TAG' IN SESSION")
        tag = rows[0][1] if rows else ""
        self.assertTrue(tag, "QUERY_TAG not set")
        json.loads(tag)

    def test_schema_and_table_iterators(self):
        db = pm("helpers.data_base")
        utils = pm("helpers.utils")
        schemas = [f.attributes()[0] for f in db.get_schema_iterator(utils.get_qsettings(), conn())]
        self.assertTrue(schemas)
        g = STATE.get("GEOGRAPHY")
        if g:
            self.assertIn(g["schema"], schemas)
            tables = [f.attributes()[0] for f in db.get_table_iterator(utils.get_qsettings(), conn(), g["schema"])]
            self.assertIn(g["table"], tables)

    # -- GEOGRAPHY layer
    def test_geography_layer_basic(self):
        g = _need_geo(self)
        lyr = _geo_layer()
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        self.assertEqual(lyr.crs().postgisSrid(), g["srid"])
        self.assertGreater(lyr.fields().count(), 0)
        self.assertGreater(lyr.featureCount(), 0)
        got = feats(lyr, limit=5)
        self.assertTrue(got)
        self.assertTrue(all(f.hasGeometry() and not f.geometry().isEmpty() for f in got))
        self.assertFalse(lyr.extent().isEmpty() and lyr.featureCount() > 1)

    def test_filter_rect_request(self):
        _need_geo(self)
        lyr = _geo_layer()
        self.assertTrue(lyr.isValid())
        full = lyr.extent()
        self.assertTrue(feats(lyr, limit=5, rect=full))

    def test_extent_mode_layer(self):
        _need_geo(self)
        base = _geo_layer()
        lyr = _geo_layer(extra="extent_mode=1", name="e2e_extent")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        self.assertTrue(feats(lyr, limit=5, rect=base.extent()))

    def test_subset_string(self):
        _need_geo(self)
        lyr = _geo_layer()
        total = lyr.featureCount()
        self.assertTrue(lyr.setSubsetString("1=1"))
        self.assertEqual(lyr.featureCount(), total)
        self.assertTrue(lyr.setSubsetString("1=0"))
        self.assertEqual(lyr.featureCount(), 0)
        lyr.setSubsetString("")
        self.assertEqual(lyr.featureCount(), total)

    def test_selection(self):
        _need_geo(self)
        lyr = _geo_layer()
        lyr.selectAll()
        self.assertGreater(lyr.selectedFeatureCount(), 0)
        lyr.removeSelection()

    def test_read_only_without_primary_key(self):
        _need_geo(self)
        lyr = _geo_layer()
        caps = lyr.dataProvider().capabilities()
        self.assertFalse(caps & QgsVectorDataProvider.Capability.AddFeatures)
        self.assertFalse(caps & QgsVectorDataProvider.Capability.DeleteFeatures)

    def test_load_all_rows_flag(self):
        g = _need_geo(self)
        lyr = _geo_layer(extra="load_all_rows=1", name="e2e_all")
        self.assertTrue(lyr.isValid())
        if g["rows"] <= 5000:
            self.assertEqual(len(feats(lyr)), g["rows"])

    # -- attribute-only and SQL layers
    def test_attribute_only_layer(self):
        g = _need_geo(self)
        uri = layer_uri(g["schema"], g["table"], "", "", "")
        lyr = snowflake_layer(uri, "e2e_attr")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        self.assertFalse(lyr.isSpatial())
        self.assertTrue(feats(lyr, limit=3))

    def test_sql_query_layer(self):
        g = _need_geo(self)
        q = f'SELECT * FROM "{g["schema"]}"."{g["table"]}" LIMIT 7'
        uri = (
            f"connection_name={conn()} sql_query={q} schema_name={g['schema']} "
            f"srid={g['srid']} geom_column={g['col']} geometry_type={g['gtype']} "
            "geo_column_type=GEOGRAPHY primary_key= single_geom_layer=1"
        )
        lyr = snowflake_layer(uri, "e2e_sql")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        self.assertEqual(len(feats(lyr)), min(7, g["rows"]))

    def test_geometry_srid_layer(self):
        g = _need_geo(self, "GEOMETRY")
        lyr = _geo_layer("GEOMETRY", name="e2e_geom")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        self.assertEqual(lyr.crs().postgisSrid(), g["srid"])
        self.assertTrue(feats(lyr, limit=3))

    # -- Processing (read-only)
    def test_execute_sql_select(self):
        r = processing_run("snowflake:executesql", {"CONNECTION": conn(), "SQL": "SELECT 1 AS N"})
        self.assertIn("Rows returned: 1", r["OUTPUT"])

    def test_execute_sql_error_is_reported(self):
        r = processing_run(
            "snowflake:executesql",
            {"CONNECTION": conn(), "SQL": "SELECT * FROM __e2e_no_such_table__"},
        )
        self.assertTrue(r["OUTPUT"].startswith("Error"), r["OUTPUT"])

    def test_import_limit_and_where(self):
        g = _need_geo(self)
        base = {
            "CONNECTION": conn(), "SCHEMA": g["schema"], "TABLE": g["table"],
            "GEO_COLUMN": g["col"], "OUTPUT_TABLE": "", "OUTPUT": "memory:e2e_import",
        }
        r = processing_run("snowflake:importfromsnowflake", {**base, "WHERE_CLAUSE": "", "LIMIT": 3})
        self.assertEqual(r["OUTPUT"].featureCount(), min(3, g["rows"]))
        r0 = processing_run("snowflake:importfromsnowflake", {**base, "WHERE_CLAUSE": "1=0", "LIMIT": 3})
        self.assertEqual(r0["OUTPUT"].featureCount(), 0)

    def test_extract_by_location_intersects(self):
        g = _need_geo(self)
        ext = _geo_layer().extent()
        flt = make_polygons([(ext.xMinimum() - 0.001, ext.yMinimum() - 0.001,
                              ext.xMaximum() + 0.001, ext.yMaximum() + 0.001)], name="e2e_filter")
        r = processing_run(
            "snowflake:extractbylocation",
            {
                "CONNECTION": conn(), "SCHEMA": g["schema"], "TABLE": g["table"],
                "GEO_COLUMN": g["col"], "FILTER_LAYER": flt, "SELECTED_ONLY": False,
                "PREDICATE": 0, "DISTANCE": None, "WHERE_CLAUSE": "", "LIMIT": 100,
                "OUTPUT_TABLE": "", "OUTPUT": "memory:e2e_extract",
            },
        )
        out = r["OUTPUT"]
        self.assertGreater(out.featureCount(), 0)

    # -- project persistence, locator, expressions
    def test_project_uri_redacts_connection(self):
        g = _need_geo(self)
        stored = _geo_layer(name="e2e_project").dataProvider().dataSourceUri()
        self.assertNotIn("connection_name=", stored)
        self.assertIn("authcfg=", stored)
        # Layers are persisted with layer.source(); UI paths build it with the authcfg token.
        uri = layer_uri(g["schema"], g["table"], g["col"], g["gtype"], "GEOGRAPHY", g["srid"])
        uri = uri.replace(f"connection_name={conn()}", pm("helpers.utils").connection_uri_token(conn()))
        self.assertTrue(uri.startswith("authcfg="), uri)
        lyr = snowflake_layer(uri, "e2e_project")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        count = lyr.featureCount()
        with tempfile.TemporaryDirectory(prefix="qgis_e2e_") as tmp:
            path = os.path.join(tmp, "e2e.qgs")
            p = QgsProject()
            p.addMapLayer(lyr)
            self.assertTrue(p.write(path))
            text = open(path, encoding="utf-8").read()
            password = pm("helpers.utils").get_auth_information(conn()).get("password") or ""
            if password:
                self.assertNotIn(password, text)
            self.assertNotIn(f"connection_name={conn()}", text)
            p2 = QgsProject()
            self.assertTrue(p2.read(path))
            loaded = list(p2.mapLayers().values())
            self.assertEqual(len(loaded), 1)
            self.assertTrue(loaded[0].isValid(), loaded[0].error().summary())
            self.assertEqual(loaded[0].featureCount(), count)

    def test_locator_finds_table(self):
        g = _need_geo(self)
        from qgis.utils import plugins

        flt = plugins[PLUGIN].locator_filter.clone()
        found = []
        flt.resultFetched.connect(lambda r: found.append(r.userData))
        # Only search this connection: others may need MFA.
        with mock.patch.object(pm("helpers.utils"), "get_connection_child_groups",
                               return_value=[conn()]):
            flt.fetchResults(g["table"], QgsLocatorContext(), QgsFeedback())
        self.assertIn(
            {"connection": conn(), "schema": g["schema"], "table": g["table"]}, found)

    def test_expression_functions(self):
        def ev(text):
            e = QgsExpression(text)
            value = e.evaluate()
            self.assertFalse(e.hasEvalError(), f"{text}: {e.evalErrorString()}")
            return value

        self.assertEqual(ev("sf_h3_resolution('89283082803ffff')"), 9)
        self.assertTrue(ev("sf_h3_is_valid('89283082803ffff')"))
        self.assertFalse(ev("sf_h3_is_valid('nope')"))
        self.assertEqual(ev("sf_h3_to_string(617700169957507071)"), "89283082803ffff")

    # -- tasks behind the Browser / Data Source Manager / SQL dialog
    def test_connect_task_catalog(self):
        g = _need_geo(self)
        task = pm("tasks.sf_connect_task").SFConnectTask(conn())
        self.assertTrue(task.run())
        schemas = {item.text(): item for item in task.rows_items}
        self.assertIn(g["schema"], schemas)
        item = schemas[g["schema"]]
        tables = {item.child(r, 1).text() for r in range(item.rowCount())}
        self.assertIn(g["table"], tables)

    def test_execute_sql_query_task(self):
        g = _need_geo(self)
        task = pm("tasks.sf_execute_sql_query_task").SFExecuteSQLQueryTask(
            f'SELECT * FROM "{g["schema"]}"."{g["table"]}"', limit=3,
            context_information={"connection_name": conn(), "schema_name": g["schema"]},
        )
        self.assertTrue(task.run())
        desc, rows, _h3 = task._result
        self.assertTrue(desc)
        self.assertEqual(len(rows), min(3, g["rows"]))

    def test_column_to_layer_task(self):
        g = _need_geo(self)
        ctx = {
            "connection_name": conn(), "database_name": STATE["database"],
            "schema_name": g["schema"], "table_name": g["table"],
            "geo_column": g["col"], "primary_key": "",
        }
        task = pm("tasks.sf_convert_column_to_layer_task").SFConvertColumnToLayerTask(
            ctx, path="e2e", zoom_on_success=False)
        ok, added = run_layer_task(task)
        try:
            self.assertTrue(ok, task._error_message)
            self.assertEqual(len(added), 1)
            self.assertTrue(added[0].isValid())
            self.assertGreater(added[0].featureCount(), 0)
        finally:
            remove_layers(added)

    def test_reconnect_keeps_layer_working(self):
        _need_geo(self)
        mgr = pm("managers.sf_connection_manager").SFConnectionManager.get_instance()
        mgr.reconnect(conn())
        lyr = _geo_layer(name="e2e_reconnect")
        self.assertTrue(lyr.isValid())
        self.assertTrue(feats(lyr, limit=3))
        self.assertEqual(sql_scalar("SELECT 1"), 1)

    def test_dialogs_construct(self):
        g = _need_geo(self)
        from qgis.utils import iface

        parent = iface.mainWindow()
        ctx = {"connection_name": conn(), "schema_name": g["schema"]}
        builders = {
            "sql": lambda: pm("dialogs.sf_sql_query_dialog").SFSQLQueryDialog(ctx, parent),
            "connection": lambda: pm("dialogs.sf_connection_string_dialog").SFConnectionStringDialog(
                parent, connection_name=conn()),
            "new_schema": lambda: pm("dialogs.sf_new_schema_dialog").SFNewSchemaDialog(conn(), parent),
            "new_table": lambda: pm("dialogs.sf_new_table_dialog").SFNewTableDialog(
                g["schema"], conn(), parent),
            "spatial_filter": lambda: pm("dialogs.sf_spatial_filter_dialog").SFSpatialFilterDialog(
                conn(), g["schema"], g["table"], g["col"], parent),
            "ask": lambda: pm("dialogs.sf_ask_dialog").SFAskDialog(ctx, parent),
            "map_brief": lambda: pm("dialogs.sf_map_brief_dialog").SFMapBriefDialog(
                ctx, iface=iface, parent=parent),
            "data_source_manager": lambda: pm("dialogs.sf_data_source_manager_widget")
            .SFDataSourceManagerWidget(None),
        }
        errors = {}
        for name, build in builders.items():
            try:
                widget = build()
                widget.close()
                widget.deleteLater()
            except Exception as exc:
                errors[name] = repr(exc)
        self.assertEqual(errors, {})

    def test_trusted_action_denied(self):
        with deny_consent():
            with self.assertRaises(QgsProcessingException):
                processing_run("snowflake:executesql", {"CONNECTION": conn(), "SQL": "SELECT 1"})


# --------------------------------------------------------------------------- tier 2


@unittest.skipUnless(CONFIG["write"], "write tier disabled (CONFIG['write']=True / SF_E2E_WRITE=1)")
class TestLiveWrite(unittest.TestCase):
    """Creates and drops a scratch schema; never touches other objects."""

    schema = None

    @classmethod
    def setUpClass(cls):
        _need_conn(cls)
        if STATE.get("scratch"):  # batch mode: reuse the schema from a previous run()
            cls.schema = STATE["scratch"]
            return
        cls.schema = f"QGIS_E2E_{time.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6].upper()}"
        sql(f'CREATE SCHEMA "{cls.schema}"')
        STATE["scratch"] = cls.schema

    @classmethod
    def tearDownClass(cls):
        if not STATE.get("keep_scratch"):
            drop_scratch()

    def setUp(self):
        # Edit tests add rows with ID >= 100; drop leftovers from an aborted earlier run
        # (a duplicate primary key makes the layer read-only and cascades failures).
        try:
            sql(f'DELETE FROM {self.fq("E2E_POINTS")} WHERE ID >= 100')
        except Exception:  # nosec B110 - table not created yet (first test)
            pass

    # helpers
    def fq(self, table):
        return f'"{self.schema}"."{table}"'

    def count(self, table):
        return sql_scalar(f"SELECT COUNT(*) FROM {self.fq(table)}")

    def points_layer_uri(self, table, **kw):
        return layer_uri(self.schema, table, "GEOM", "Point", "GEOGRAPHY", 4326, **kw)

    # tests are ordered by name
    def test_01_export_geography_points(self):
        export_layer(make_points(20), self.schema, "E2E_POINTS")
        self.assertEqual(self.count("E2E_POINTS"), 20)
        self.assertEqual(column_type(self.schema, "E2E_POINTS", "GEOM"), "GEOGRAPHY")
        self.assertEqual(column_type(self.schema, "E2E_POINTS", "FLAG"), "BOOLEAN")
        self.assertEqual(column_type(self.schema, "E2E_POINTS", "D"), "DATE")
        self.assertAlmostEqual(
            float(sql_scalar(f'SELECT MAX(ST_X(GEOM)) FROM {self.fq("E2E_POINTS")}')), 0.19, places=6)

    def test_02_export_geometry_3857(self):
        rect = (0, 0, 111319.49, 111325.14)
        export_layer(make_polygons([rect, (200000, 0, 300000, 100000)], "epsg:3857"),
                     self.schema, "E2E_POLYS_3857")
        self.assertEqual(self.count("E2E_POLYS_3857"), 2)
        self.assertEqual(column_type(self.schema, "E2E_POLYS_3857", "GEOM"), "GEOMETRY")
        self.assertEqual(sql_scalar(f'SELECT ST_SRID(GEOM) FROM {self.fq("E2E_POLYS_3857")} LIMIT 1'), 3857)
        # GEOMETRY layers must load with the column SRID and render features
        lyr = snowflake_layer(
            layer_uri(self.schema, "E2E_POLYS_3857", "GEOM", "Polygon", "GEOMETRY", 3857),
            "e2e_geom3857",
        )
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        self.assertEqual(lyr.crs().postgisSrid(), 3857)
        self.assertEqual(len(feats(lyr)), 2)

    def test_03_export_special_strings_and_nulls(self):
        names = ["plain", "O'Brien", 'say "hi"', "comma,sep", "line\nbreak", "\\N",
                 "ü 漢字 😀", None, "tab\tsep", "semi;colon"]
        export_layer(make_points(len(names), "e2e_special", names=names), self.schema, "E2E_SPECIAL")
        got = [r[0] for r in sql(f'SELECT NAME FROM {self.fq("E2E_SPECIAL")} ORDER BY ID')]
        self.assertEqual(got, names)

    def test_04_reload_with_primary_key_is_editable(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_edit")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        caps = lyr.dataProvider().capabilities()
        for cap in ("AddFeatures", "DeleteFeatures", "ChangeAttributeValues", "ChangeGeometries"):
            self.assertTrue(caps & getattr(QgsVectorDataProvider.Capability, cap), cap)
        self.assertEqual(lyr.featureCount(), 20)

    def _fid_for(self, lyr, pk_value):
        """Feature id of the row with ID == pk_value, from an unfiltered scan."""
        lyr.dataProvider().reloadData()
        for f in lyr.getFeatures():
            if f["ID"] == pk_value:
                return f.id()
        self.fail(f"row ID={pk_value} not found")

    def test_05_edit_cycle_add_change_delete(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_edit")
        self.assertTrue(lyr.isValid())
        # add
        self.assertTrue(lyr.startEditing())
        f = QgsFeature(lyr.fields())
        f.setAttribute("ID", 100)
        f.setAttribute("NAME", "added")
        f.setAttribute("VAL", 9.5)
        f.setAttribute("FLAG", True)
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(1, 1)))
        self.assertTrue(lyr.addFeature(f))
        self.assertTrue(lyr.commitChanges(), lyr.commitErrors())
        self.assertEqual(self.count("E2E_POINTS"), 21)
        self.assertEqual(sql_scalar(f'SELECT NAME FROM {self.fq("E2E_POINTS")} WHERE ID = 100'), "added")
        # change attribute
        fid = self._fid_for(lyr, 1)
        self.assertTrue(lyr.startEditing())
        self.assertTrue(lyr.changeAttributeValue(fid, lyr.fields().indexOf("NAME"), "changed"))
        self.assertTrue(lyr.commitChanges(), lyr.commitErrors())
        self.assertEqual(sql_scalar(f'SELECT NAME FROM {self.fq("E2E_POINTS")} WHERE ID = 1'), "changed")
        self.assertEqual(sql_scalar(f'SELECT NAME FROM {self.fq("E2E_POINTS")} WHERE ID = 2'), "name_1")
        # delete
        fid = self._fid_for(lyr, 100)
        self.assertTrue(lyr.startEditing())
        self.assertTrue(lyr.deleteFeature(fid))
        self.assertTrue(lyr.commitChanges(), lyr.commitErrors())
        self.assertEqual(self.count("E2E_POINTS"), 20)
        self.assertEqual(sql_scalar(f'SELECT COUNT(*) FROM {self.fq("E2E_POINTS")} WHERE ID = 100'), 0)
        sql(f'UPDATE {self.fq("E2E_POINTS")} SET NAME = \'name_0\' WHERE ID = 1')  # restore

    def test_05c_edit_geometry(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_edit_geom")
        self.assertTrue(lyr.isValid())
        fid = self._fid_for(lyr, 3)
        self.assertTrue(lyr.startEditing())
        self.assertTrue(lyr.changeGeometry(fid, QgsGeometry.fromPointXY(QgsPointXY(7, 7))))
        ok = lyr.commitChanges()
        errors = lyr.commitErrors()
        if not ok:
            lyr.rollBack()
        try:
            self.assertTrue(ok, errors)
            self.assertAlmostEqual(
                float(sql_scalar(f'SELECT ST_X(GEOM) FROM {self.fq("E2E_POINTS")} WHERE ID = 3')), 7.0, places=6)
        finally:
            sql(f'UPDATE {self.fq("E2E_POINTS")} SET GEOM = TO_GEOGRAPHY(\'POINT(0.02 0.5)\') WHERE ID = 3')

    def test_05d_feature_ids_stable_across_requests(self):
        """A feature must keep one id whether fetched by a scan or a filtered request,
        otherwise edits made on a filtered/selected feature hit the wrong row."""
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_fid")
        self.assertTrue(lyr.isValid())
        # Filtered requests FIRST, before anything loaded the provider's feature cache.
        filtered = {}
        for pk in (3, 7):
            filtered[pk] = next(
                lyr.getFeatures(QgsFeatureRequest().setFilterExpression(f'"ID" = {pk}'))
            ).id()
        scan = {f["ID"]: f.id() for f in lyr.getFeatures()}
        for pk, fid in filtered.items():
            self.assertEqual(fid, scan[pk], f"ID={pk}: filtered request returned a different fid")

    def test_05b_edit_date_attribute(self):
        """DATE values from QDate must be bound as supported Python types."""
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_edit_date")
        self.assertTrue(lyr.isValid())
        before = self.count("E2E_POINTS")
        self.assertTrue(lyr.startEditing())
        f = QgsFeature(lyr.fields())
        f.setAttribute("ID", 200)
        f.setAttribute("NAME", "with date")
        f.setAttribute("D", QDate(2024, 2, 2))
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(2, 2)))
        self.assertTrue(lyr.addFeature(f))
        ok = lyr.commitChanges()
        errors = lyr.commitErrors()
        if not ok:
            lyr.rollBack()
        try:
            self.assertTrue(ok, errors)
            self.assertEqual(
                str(sql_scalar(f'SELECT D FROM {self.fq("E2E_POINTS")} WHERE ID = 200')), "2024-02-02")
        finally:
            sql(f'DELETE FROM {self.fq("E2E_POINTS")} WHERE ID = 200')
        self.assertEqual(self.count("E2E_POINTS"), before)

    def test_06_same_table_export_is_blocked(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_same")
        self.assertTrue(lyr.isValid())
        before = self.count("E2E_POINTS")
        with self.assertRaises(Exception):
            export_layer(lyr, self.schema, "E2E_POINTS")
        self.assertEqual(self.count("E2E_POINTS"), before)

    def test_07_export_snowflake_layer_to_new_table(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_roundtrip")
        self.assertTrue(lyr.isValid())
        export_layer(lyr, self.schema, "E2E_POINTS_COPY")
        self.assertEqual(self.count("E2E_POINTS_COPY"), self.count("E2E_POINTS"))
        self.assertEqual(column_type(self.schema, "E2E_POINTS_COPY", "GEOM"), "GEOGRAPHY")

    def test_08_import_where_clause(self):
        r = processing_run(
            "snowflake:importfromsnowflake",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS",
             "GEO_COLUMN": "GEOM", "WHERE_CLAUSE": "ID <= 5", "LIMIT": 100,
             "OUTPUT_TABLE": "", "OUTPUT": "memory:e2e_import_where"},
        )
        self.assertEqual(r["OUTPUT"].featureCount(), 5)

    def test_09_extract_by_location_predicates(self):
        # points x = 0.00 .. 0.19 at y=0.5; this box covers x <= 0.095 -> 10 points
        flt = make_polygons([(-0.01, 0.4, 0.095, 0.6)], name="e2e_flt")
        base = {
            "CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS",
            "GEO_COLUMN": "GEOM", "FILTER_LAYER": flt, "SELECTED_ONLY": False,
            "WHERE_CLAUSE": "", "LIMIT": 100, "OUTPUT_TABLE": "",
            "OUTPUT": "memory:e2e_extract",
        }
        r = processing_run("snowflake:extractbylocation", {**base, "PREDICATE": 0, "DISTANCE": None})
        self.assertEqual(r["OUTPUT"].featureCount(), 10)
        r = processing_run("snowflake:extractbylocation", {**base, "PREDICATE": 2, "DISTANCE": None})
        self.assertEqual(r["OUTPUT"].featureCount(), 10)  # table feature within filter
        r = processing_run("snowflake:extractbylocation", {**base, "PREDICATE": 3, "DISTANCE": 500})
        self.assertGreaterEqual(r["OUTPUT"].featureCount(), 10)  # within distance

    def test_10_buffer_table(self):
        processing_run(
            "snowflake:buffertable",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS",
             "GEO_COLUMN": "GEOM", "DISTANCE": 100, "OUTPUT_TABLE": "E2E_BUF", "OVERWRITE": False},
        )
        self.assertEqual(self.count("E2E_BUF"), self.count("E2E_POINTS"))

    def test_11_spatial_join(self):
        export_layer(make_polygons([(-0.01, 0.4, 0.095, 0.6)], name="e2e_areas"),
                     self.schema, "E2E_AREAS")
        processing_run(
            "snowflake:spatialjoin",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "LEFT_TABLE": "E2E_POINTS",
             "LEFT_GEO": "GEOM", "RIGHT_TABLE": "E2E_AREAS", "RIGHT_GEO": "GEOM",
             "PREDICATE": 0, "DISTANCE": None, "OUTPUT_TABLE": "E2E_JOIN", "OVERWRITE": False},
        )
        self.assertEqual(self.count("E2E_JOIN"), 10)

    def test_12_h3_index_load_and_export(self):
        processing_run(
            "snowflake:h3index",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS",
             "GEO_COLUMN": "GEOM", "RESOLUTION": 7, "OUTPUT_TABLE": "E2E_H3", "OVERWRITE": False},
        )
        self.assertGreater(self.count("E2E_H3"), 0)
        h3_type = column_type(self.schema, "E2E_H3", "H3_INDEX")
        self.assertIn(h3_type, ("TEXT", "NUMBER"))
        uri = layer_uri(self.schema, "E2E_H3", "H3_INDEX", "Polygon", h3_type, 4326)
        lyr = snowflake_layer(uri, "e2e_h3")
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        got = feats(lyr, limit=5)
        self.assertTrue(got)
        self.assertTrue(all(f.geometry().type() == Qgis.GeometryType.Polygon for f in got))
        # smart export keeps the H3 index column (not polygon WKB)
        export_layer(lyr, self.schema, "E2E_H3_COPY", geom_col="H3_INDEX")
        self.assertIn(column_type(self.schema, "E2E_H3_COPY", "H3_INDEX"), ("TEXT", "NUMBER"))
        src = {r[0] for r in sql(f'SELECT H3_INDEX::VARCHAR FROM {self.fq("E2E_H3")}')}
        dst = {r[0] for r in sql(f'SELECT H3_INDEX::VARCHAR FROM {self.fq("E2E_H3_COPY")}')}
        self.assertEqual(src, dst)

    def test_13_overwrite_guard(self):
        before = sql_scalar(f'SELECT MAX(ST_AREA(GEOM)) FROM {self.fq("E2E_BUF")}')
        try:  # may raise or report an error string; either way the table must survive
            processing_run(
                "snowflake:buffertable",
                {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS",
                 "GEO_COLUMN": "GEOM", "DISTANCE": 1, "OUTPUT_TABLE": "E2E_BUF", "OVERWRITE": False},
            )
        except Exception:  # nosec B110 - expected
            pass
        after = sql_scalar(f'SELECT MAX(ST_AREA(GEOM)) FROM {self.fq("E2E_BUF")}')
        self.assertEqual(before, after, "OVERWRITE=False must not replace an existing table")

    # -- provider pushdown (E2E_POINTS: ID 1..20, VAL = ID * 1.5, NAME = name_<ID-1>)
    def test_14_subset_expression_pushdown(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_subset")
        expr = '"ID" > 5 AND "NAME" LIKE \'name_1%\''
        self.assertTrue(lyr.setSubsetString(expr))
        expected = sql_scalar(
            f"SELECT COUNT(*) FROM {self.fq('E2E_POINTS')} WHERE ID > 5 AND NAME LIKE 'name_1%'")
        self.assertEqual(expected, 10)
        self.assertEqual(lyr.featureCount(), expected)
        self.assertEqual(len(feats(lyr)), expected)
        self.assertEqual(lyr.subsetString(), expr)
        self.assertIn("filter=", lyr.dataProvider().dataSourceUri())

    def test_15_filter_expression_and_fids(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_req")
        got = list(lyr.getFeatures(QgsFeatureRequest().setFilterExpression('"VAL" >= 15')))
        self.assertEqual(sorted(f["ID"] for f in got), list(range(10, 21)))
        scan = {f["ID"]: f.id() for f in lyr.getFeatures()}
        want = {2, 9, 17}
        by_fid = list(lyr.getFeatures(QgsFeatureRequest().setFilterFids([scan[i] for i in want])))
        self.assertEqual({f["ID"] for f in by_fid}, want)
        self.assertEqual(len(feats(lyr, limit=4)), 4)

    def test_16_unique_min_max_pushdown(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_agg")
        dp = lyr.dataProvider()
        val, flag = lyr.fields().indexOf("VAL"), lyr.fields().indexOf("FLAG")
        self.assertEqual(dp.uniqueValues(flag), {True, False})
        self.assertAlmostEqual(float(dp.minimumValue(val)), 1.5)
        self.assertAlmostEqual(float(dp.maximumValue(val)), 30.0)
        self.assertTrue(lyr.setSubsetString('"ID" <= 4'))
        self.assertAlmostEqual(float(lyr.dataProvider().maximumValue(val)), 6.0)
        self.assertEqual(len(lyr.uniqueValues(lyr.fields().indexOf("ID"))), 4)

    # -- Processing parameter paths not covered above
    def _extract(self, table, flt, predicate, **kw):
        params = {
            "CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": table,
            "GEO_COLUMN": "GEOM", "FILTER_LAYER": flt, "SELECTED_ONLY": False,
            "PREDICATE": predicate, "DISTANCE": None, "WHERE_CLAUSE": "", "LIMIT": 100,
            "OUTPUT_TABLE": "", "OUTPUT": "memory:e2e_extract",
        }
        params.update(kw)
        return processing_run("snowflake:extractbylocation", params)

    def test_17_extract_contains_selected_only(self):
        # E2E_AREAS (test_11) is one box (-0.01, 0.4, 0.095, 0.6)
        pts = QgsVectorLayer("Point?crs=epsg:4326&field=ID:integer", "e2e_flt_pts", "memory")
        inside, outside = QgsFeature(pts.fields()), QgsFeature(pts.fields())
        inside.setAttributes([1])
        inside.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(0.05, 0.5)))
        outside.setAttributes([2])
        outside.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(0.5, 0.5)))
        pts.dataProvider().addFeatures([inside, outside])
        fids = {f["ID"]: f.id() for f in pts.getFeatures()}
        pts.selectByIds([fids[1]])
        r = self._extract("E2E_AREAS", pts, 1, SELECTED_ONLY=True)
        self.assertEqual(r["OUTPUT"].featureCount(), 1)
        pts.selectByIds([fids[2]])
        r = self._extract("E2E_AREAS", pts, 1, SELECTED_ONLY=True)
        self.assertEqual(r["OUTPUT"].featureCount(), 0)
        big = make_polygons([(-1, -1, 1, 1)], name="e2e_flt_big")
        r = self._extract("E2E_POINTS", big, 0, LIMIT=0)
        self.assertEqual(r["OUTPUT"].featureCount(), 20)

    def test_18_import_and_extract_output_table(self):
        processing_run(
            "snowflake:importfromsnowflake",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS",
             "GEO_COLUMN": "GEOM", "WHERE_CLAUSE": "ID <= 5", "LIMIT": 0,
             "OUTPUT_TABLE": "E2E_IMPORT_CTAS", "OUTPUT": "memory:e2e_unused"},
        )
        self.assertEqual(self.count("E2E_IMPORT_CTAS"), 5)
        self.assertEqual(column_type(self.schema, "E2E_IMPORT_CTAS", "GEOM"), "GEOGRAPHY")
        flt = make_polygons([(-0.01, 0.4, 0.095, 0.6)], name="e2e_flt")
        self._extract("E2E_POINTS", flt, 0, OUTPUT_TABLE="E2E_EXTRACT_CTAS")
        self.assertEqual(self.count("E2E_EXTRACT_CTAS"), 10)
        self.assertEqual(column_type(self.schema, "E2E_EXTRACT_CTAS", "GEOM"), "GEOGRAPHY")

    def test_19_overwrite_true_replaces(self):
        base = {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POINTS", "GEO_COLUMN": "GEOM"}
        before = sql_scalar(f'SELECT MAX(ST_AREA(GEOM)) FROM {self.fq("E2E_BUF")}')
        processing_run("snowflake:buffertable",
                       {**base, "DISTANCE": 1, "OUTPUT_TABLE": "E2E_BUF", "OVERWRITE": True})
        after = sql_scalar(f'SELECT MAX(ST_AREA(GEOM)) FROM {self.fq("E2E_BUF")}')
        self.assertLess(after, before)
        processing_run("snowflake:h3index",
                       {**base, "RESOLUTION": 9, "OUTPUT_TABLE": "E2E_H3", "OVERWRITE": True})
        self.assertEqual(
            sql_scalar(f'SELECT MIN(H3_GET_RESOLUTION(H3_INDEX)) FROM {self.fq("E2E_H3")}'), 9)
        processing_run(
            "snowflake:spatialjoin",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "LEFT_TABLE": "E2E_POINTS",
             "LEFT_GEO": "GEOM", "RIGHT_TABLE": "E2E_AREAS", "RIGHT_GEO": "GEOM",
             "PREDICATE": 3, "DISTANCE": 100000, "OUTPUT_TABLE": "E2E_JOIN", "OVERWRITE": True},
        )
        self.assertEqual(self.count("E2E_JOIN"), 20)

    def test_20_spatial_join_within_and_dwithin(self):
        def join(predicate, distance, out):
            processing_run(
                "snowflake:spatialjoin",
                {"CONNECTION": conn(), "SCHEMA": self.schema, "LEFT_TABLE": "E2E_POINTS",
                 "LEFT_GEO": "GEOM", "RIGHT_TABLE": "E2E_AREAS", "RIGHT_GEO": "GEOM",
                 "PREDICATE": predicate, "DISTANCE": distance, "OUTPUT_TABLE": out,
                 "OVERWRITE": False},
            )
            return self.count(out)

        self.assertEqual(join(2, None, "E2E_JOIN_WITHIN"), 10)
        n = join(3, 2000, "E2E_JOIN_DWITHIN")  # 0.01 deg ~ 1.1 km: adds a few points
        self.assertGreater(n, 10)
        self.assertLess(n, 20)

    def test_21_buffer_geometry_table(self):
        processing_run(
            "snowflake:buffertable",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_POLYS_3857",
             "GEO_COLUMN": "GEOM", "DISTANCE": 10, "OUTPUT_TABLE": "E2E_BUF_3857", "OVERWRITE": False},
        )
        self.assertEqual(self.count("E2E_BUF_3857"), 2)
        self.assertEqual(column_type(self.schema, "E2E_BUF_3857", "GEOM"), "GEOMETRY")
        self.assertEqual(sql_scalar(f'SELECT ST_SRID(GEOM) FROM {self.fq("E2E_BUF_3857")} LIMIT 1'), 3857)
        grew = sql_scalar(
            f'SELECT MIN(ST_AREA(b.GEOM) - ST_AREA(p.GEOM)) FROM {self.fq("E2E_BUF_3857")} b '
            f'JOIN {self.fq("E2E_POLYS_3857")} p ON b.ID = p.ID')
        self.assertGreater(float(grew), 0)

    # -- export paths
    def test_22_export_values_fallback(self):
        alg = pm("qgis_snowflake_connector_algorithm")
        err = pm("helpers.bulk_load").StageUploadError("forced by e2e")
        names = ["plain", "O'Brien", 'say "hi"', "comma,sep", "line\nbreak", "\\N",
                 "ü 漢字 😀", None, "tab\tsep", "semi;colon"]
        with mock.patch.object(alg, "stage_and_copy", side_effect=err) as staged, \
                mock.patch.object(alg.QGISSnowflakeConnectorAlgorithm, "_insert_via_values",
                                  autospec=True,
                                  side_effect=alg.QGISSnowflakeConnectorAlgorithm._insert_via_values) as values:
            export_layer(make_points(len(names), "e2e_values", names=names), self.schema, "E2E_VALUES")
        self.assertTrue(staged.called)
        self.assertTrue(values.called)
        got = [r[0] for r in sql(f'SELECT NAME FROM {self.fq("E2E_VALUES")} ORDER BY ID')]
        self.assertEqual(got, names)
        self.assertEqual(column_type(self.schema, "E2E_VALUES", "D"), "DATE")

    def test_23_export_append_variant(self):
        sql(f'CREATE TABLE {self.fq("E2E_VARIANT")} (ID NUMBER, PROPS VARIANT, GEOM GEOGRAPHY)')
        lyr = QgsVectorLayer("Point?crs=epsg:4326&field=ID:integer&field=PROPS:string",
                             "e2e_variant", "memory")
        rows = []
        for i, props in enumerate(['{"a": 1, "tags": ["x"]}', '{"a": 2}']):
            f = QgsFeature(lyr.fields())
            f.setAttributes([i + 1, props])
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i, i)))
            rows.append(f)
        lyr.dataProvider().addFeatures(rows)
        export_layer(lyr, self.schema, "E2E_VARIANT")
        export_layer(lyr, self.schema, "E2E_VARIANT")  # second run appends
        self.assertEqual(self.count("E2E_VARIANT"), 4)
        self.assertEqual(
            sql(f'SELECT DISTINCT TYPEOF(PROPS) FROM {self.fq("E2E_VARIANT")}'), [("OBJECT",)])
        self.assertEqual(sql_scalar(
            f'SELECT SUM(PROPS:a::INT) FROM {self.fq("E2E_VARIANT")}'), 6)
        self.assertEqual(sql_scalar(
            f'SELECT PROPS:tags[0]::STRING FROM {self.fq("E2E_VARIANT")} WHERE ID = 1 LIMIT 1'), "x")

    # -- edit paths
    def test_24_add_delete_field(self):
        lyr = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID"), "e2e_fields")
        self.assertTrue(lyr.isValid())
        try:
            self.assertTrue(lyr.startEditing())
            self.assertTrue(lyr.addAttribute(string_field("EXTRA")))
            self.assertTrue(lyr.commitChanges(), lyr.commitErrors())
            self.assertEqual(column_type(self.schema, "E2E_POINTS", "EXTRA"), "TEXT")
            self.assertTrue(lyr.startEditing())
            self.assertTrue(lyr.deleteAttribute(lyr.fields().indexOf("EXTRA")))
            self.assertTrue(lyr.commitChanges(), lyr.commitErrors())
            self.assertIsNone(column_type(self.schema, "E2E_POINTS", "EXTRA"))
        finally:
            if lyr.isEditable():
                lyr.rollBack()
            sql(f'ALTER TABLE {self.fq("E2E_POINTS")} DROP COLUMN IF EXISTS EXTRA')

    def test_25_read_only_reasons(self):
        q = f'SELECT * FROM {self.fq("E2E_POINTS")}'
        sql_layer = snowflake_layer(
            f"connection_name={conn()} sql_query={q} schema_name={self.schema} srid=4326 "
            "geom_column=GEOM geometry_type=Point geo_column_type=GEOGRAPHY primary_key=ID "
            "single_geom_layer=1",
            "e2e_ro_sql",
        )
        extent = snowflake_layer(self.points_layer_uri("E2E_POINTS", pk="ID", extra="extent_mode=1"),
                                 "e2e_ro_extent")
        for lyr in (sql_layer, extent):
            self.assertTrue(lyr.isValid(), lyr.error().summary())
            caps = lyr.dataProvider().capabilities()
            self.assertFalse(caps & QgsVectorDataProvider.Capability.AddFeatures, lyr.name())
            self.assertFalse(caps & QgsVectorDataProvider.Capability.ChangeAttributeValues, lyr.name())

    def test_26_execute_sql_dml_rowcount(self):
        r = processing_run(
            "snowflake:executesql",
            {"CONNECTION": conn(), "SQL": f'UPDATE {self.fq("E2E_POINTS")} SET VAL = VAL WHERE ID <= 3'},
        )
        self.assertIn("Rows affected: 3", r["OUTPUT"])

    def test_27_geometry_edit_keeps_srid(self):
        lyr = snowflake_layer(
            layer_uri(self.schema, "E2E_POLYS_3857", "GEOM", "Polygon", "GEOMETRY", 3857, pk="ID"),
            "e2e_edit_3857",
        )
        self.assertTrue(lyr.isValid(), lyr.error().summary())
        fid = next(f.id() for f in lyr.getFeatures() if f["ID"] == 1)
        self.assertTrue(lyr.startEditing())
        self.assertTrue(lyr.changeGeometry(fid, QgsGeometry.fromRect(QgsRectangle(0, 0, 1000, 1000))))
        ok = lyr.commitChanges()
        errors = lyr.commitErrors()
        if not ok:
            lyr.rollBack()
        self.assertTrue(ok, errors)
        row = sql(f'SELECT ST_SRID(GEOM), ST_XMAX(GEOM) FROM {self.fq("E2E_POLYS_3857")} WHERE ID = 1')[0]
        self.assertEqual(row[0], 3857)
        self.assertAlmostEqual(float(row[1]), 1000.0, places=3)

    # -- Browser "Download with spatial filter" and oversized filters
    def test_28_spatial_filter_dialog_to_layer(self):
        dlg = pm("dialogs.sf_spatial_filter_dialog").SFSpatialFilterDialog(
            conn(), self.schema, "E2E_POINTS", "GEOM")
        try:
            dlg.radio_extent.setChecked(True)
            for edit, v in zip((dlg.xmin_edit, dlg.ymin_edit, dlg.xmax_edit, dlg.ymax_edit),
                               ("-0.01", "0.4", "0.095", "0.6")):
                edit.setText(v)
            dlg.where_edit.setPlainText("ID > 2")
            dlg.limit_spin.setValue(0)
            query = dlg.build_sql()
        finally:
            dlg.deleteLater()
        self.assertIn("ST_INTERSECTS", query.upper())
        ctx = {"connection_name": conn(), "schema_name": self.schema, "geo_column_name": "GEOM",
               "geo_column_type_is_h3": False, "primary_key": ""}
        task = pm("tasks.sf_convert_sql_query_to_layer_task").SFConvertSQLQueryToLayerTask(
            query, "e2e_spatial_filter", ctx, zoom_on_success=False)
        ok, added = run_layer_task(task)
        try:
            self.assertTrue(ok, task._error_message)
            self.assertEqual(len(added), 1)
            self.assertEqual(added[0].featureCount(), 8)  # IDs 3..10
        finally:
            remove_layers(added)

    def test_29_oversized_filter_uses_temp_table(self):
        # 60k-vertex circle, WKT > 800k chars (the inline limit). Radius 0.0455 around
        # (0.05, 0.5) contains points x = 0.01..0.09 -> 9 points.
        n = 60000
        ring = [QgsPointXY(0.05 + 0.0455 * math.cos(2 * math.pi * k / n),
                           0.5 + 0.0455 * math.sin(2 * math.pi * k / n)) for k in range(n)]
        lyr = QgsVectorLayer("Polygon?crs=epsg:4326", "e2e_big_filter", "memory")
        f = QgsFeature()
        f.setGeometry(QgsGeometry.fromPolygonXY([ring + [ring[0]]]))
        lyr.dataProvider().addFeatures([f])
        temp = pm("helpers.filter_temp_table")
        with mock.patch.object(temp, "create_filter_temp_table",
                               wraps=temp.create_filter_temp_table) as create:
            r = self._extract("E2E_POINTS", lyr, 0)
        self.assertTrue(create.called, "filter was sent inline, not via a temp table")
        self.assertEqual(r["OUTPUT"].featureCount(), 9)

    def test_30_mixed_geometry_table(self):
        sql(f"CREATE TABLE {self.fq('E2E_MIXED')} (ID NUMBER, GEOM GEOGRAPHY) AS "
            "SELECT COLUMN1, TO_GEOGRAPHY(COLUMN2) FROM VALUES (1, 'POINT(1 1)'), (2, 'POINT(2 2)'), "
            "(3, 'POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))')")
        r = processing_run(
            "snowflake:importfromsnowflake",
            {"CONNECTION": conn(), "SCHEMA": self.schema, "TABLE": "E2E_MIXED",
             "GEO_COLUMN": "GEOM", "WHERE_CLAUSE": "", "LIMIT": 0,
             "OUTPUT_TABLE": "", "OUTPUT": "memory:e2e_mixed"},
        )
        out = r["OUTPUT"]
        self.assertEqual(out.featureCount(), 3)
        self.assertEqual(QgsWkbTypes.flatType(out.wkbType()), QgsWkbTypes.Type.GeometryCollection)
        self.assertEqual(out.crs().postgisSrid(), 4326)
        ctx = {"connection_name": conn(), "database_name": STATE["database"],
               "schema_name": self.schema, "table_name": "E2E_MIXED",
               "geo_column": "GEOM", "primary_key": ""}
        task = pm("tasks.sf_convert_column_to_layer_task").SFConvertColumnToLayerTask(
            ctx, path="e2e_mixed", zoom_on_success=False)
        ok, added = run_layer_task(task)
        try:
            self.assertTrue(ok, task._error_message)
            counts = {QgsWkbTypes.geometryDisplayString(lyr.geometryType()): lyr.featureCount()
                      for lyr in added}
            self.assertEqual(counts, {"Point": 2, "Polygon": 1})
        finally:
            remove_layers(added)

    def test_31_export_denied_creates_nothing(self):
        with deny_consent():
            with self.assertRaises(QgsProcessingException):
                export_layer(make_points(3, "e2e_denied"), self.schema, "E2E_DENIED")
        self.assertEqual(sql_scalar(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE "
            f"TABLE_SCHEMA = '{self.schema}' AND TABLE_NAME = 'E2E_DENIED'"), 0)

    def test_32_large_export_multi_file(self):
        n = 120_000  # > ROWS_PER_FILE (100k): two staged files
        self.assertGreater(n, pm("helpers.bulk_load").ROWS_PER_FILE)
        lyr = QgsVectorLayer("Point?crs=epsg:4326&field=ID:integer", "e2e_large", "memory")
        fields = lyr.fields()
        batch = []
        for i in range(n):
            f = QgsFeature(fields)
            f.setAttributes([i])
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY((i % 1000) * 0.001, (i // 1000) * 0.001)))
            batch.append(f)
        lyr.dataProvider().addFeatures(batch)
        export_layer(lyr, self.schema, "E2E_LARGE")
        self.assertEqual(self.count("E2E_LARGE"), n)
        self.assertEqual(sql_scalar(f'SELECT COUNT(DISTINCT ID) FROM {self.fq("E2E_LARGE")}'), n)


def drop_scratch():
    """Drop the write tier's scratch schema (only ever a ``QGIS_E2E_*`` schema)."""
    schema = STATE.pop("scratch", None)
    if schema and schema.startswith("QGIS_E2E_"):
        sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def cleanup():
    """Finish a batched run: drop the scratch schema and restore patches/layers."""
    STATE["keep_scratch"] = False
    try:
        drop_scratch()
    finally:
        tearDownModule()


# --------------------------------------------------------------------------- tier 3


@unittest.skipUnless(CONFIG["cortex"], "cortex tier disabled (CONFIG['cortex']=True / SF_E2E_CORTEX=1)")
class TestLiveCortex(unittest.TestCase):
    """Spends Cortex credits (one short AI_COMPLETE call)."""

    @classmethod
    def setUpClass(cls):
        _need_conn(cls)

    def test_models_and_ask_sql(self):
        cx = pm("helpers.cortex")
        available = cx.fetch_cortex_base_models(conn())
        models = cx.models_for_ask_snowflake(available)
        self.assertTrue(models)
        model = cx.choose_model(models, None, cx.DEFAULT_SQL_MODEL)
        g = STATE.get("GEOGRAPHY")
        if not g:
            self.skipTest("no GEOGRAPHY table to ask about")
        cols = sql(
            "SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_SCHEMA = '{g['schema']}' AND TABLE_NAME = '{g['table']}'"
        )
        ctx, _ = cx.build_schema_context(cols)
        prompt = cx.build_sql_prompt(
            f"How many rows are in {g['table']}?", ctx, STATE["database"], g["schema"]
        )
        answer = sql_scalar("SELECT AI_COMPLETE(%s, %s)" % (_lit(model), _lit(prompt)))
        extracted = cx.extract_sql(answer)
        self.assertTrue(extracted.upper().lstrip("( ").startswith(("SELECT", "WITH")), answer)
        try:
            sql("EXPLAIN " + extracted, g["schema"])  # valid, read-only SQL
        except Exception as exc:
            self.fail(f"generated SQL is not valid: {exc}\nmodel answer: {answer!r}\nextracted: {extracted!r}")

    def test_ask_task(self):
        """Ask Snowflake dialog path: the task fetches schema context itself."""
        g = STATE.get("GEOGRAPHY")
        if not g:
            self.skipTest("no GEOGRAPHY table to ask about")
        cx = pm("helpers.cortex")
        model = cx.choose_model(
            cx.models_for_ask_snowflake(cx.fetch_cortex_base_models(conn())), None, cx.DEFAULT_SQL_MODEL)
        task = pm("tasks.sf_cortex_complete_task").SFCortexCompleteTask(
            conn(), model, question=f"How many rows are in {g['table']}?",
            database=STATE["database"], schema=g["schema"],
            context_information={"connection_name": conn(), "schema_name": g["schema"]},
        )
        errors = []
        task.on_handle_error.connect(lambda title, msg: errors.append(f"{title}: {msg}"))
        self.assertTrue(task.run(), errors)
        extracted = cx.extract_sql(task._response)
        self.assertTrue(extracted.upper().lstrip("( ").startswith(("SELECT", "WITH")), task._response)
        sql("EXPLAIN " + extracted, g["schema"])

    def test_map_brief_task(self):
        """Map brief path: render a PNG, send it to a multimodal model, parse sections."""
        cx = pm("helpers.cortex")
        capture = pm("helpers.map_capture")
        models = cx.models_for_map_brief(cx.fetch_cortex_base_models(conn()))
        if not models:
            self.skipTest("no multimodal Cortex model available")
        model = cx.choose_model(models, None, cx.DEFAULT_MULTIMODAL_MODEL)
        from qgis.utils import iface

        canvas_png, _ = capture.render_canvas_png(iface.mapCanvas())
        os.remove(canvas_png)
        lyr = make_polygons([(0, 0, 1, 1), (2, 0, 3, 1), (0, 2, 1, 3)], name="e2e_brief")
        settings = QgsMapSettings()
        settings.setLayers([lyr])
        settings.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
        settings.setExtent(QgsRectangle(-0.5, -0.5, 3.5, 3.5))
        settings.setOutputSize(QSize(400, 400))
        job = QgsMapRendererParallelJob(settings)
        job.start()
        job.waitForFinished()
        fd, png = tempfile.mkstemp(prefix="qgis_e2e_", suffix=".png")
        os.close(fd)
        self.assertTrue(job.renderedImage().save(png, "PNG"))
        session = pm("helpers.map_stage").MapImageSession(conn(), STATE["database"], "PUBLIC")
        session.set_local_png(png)
        try:
            context = cx.build_map_context(
                extent_wkt="POLYGON((-0.5 -0.5, 3.5 -0.5, 3.5 3.5, -0.5 3.5, -0.5 -0.5))",
                scale=0.0, crs_authid="EPSG:4326",
                layer_blocks=[cx.format_layer_block(capture.collect_layer_record(lyr, 0))],
            )
            task = pm("tasks.sf_map_brief_task").SFMapBriefTask(
                session, model, cx.build_brief_prompt("", context))
            ok = task.run()
            self.assertTrue(ok, f"{task._error_title}: {task._error_message}")
            sections = cx.split_brief_sections(task._response)
            filled = [s for s in cx.BRIEF_SECTIONS if sections.get(s, "").strip()]
            self.assertGreaterEqual(len(filled), 2, task._response)
        finally:
            session.release()
            session.cleanup_local_png()


def _lit(text: str) -> str:
    return pm("helpers.sql").quote_literal(text)


# --------------------------------------------------------------------------- runner


def run(verbosity: int = 2, only=None, keep_scratch: bool = False):
    """Build and run the suite honouring CONFIG; returns the unittest result.

    ``only``: substring (or list of substrings) matched against test ids, e.g.
    ``run(only="TestLiveReadOnly.test_geography")``. Use it to run in batches when
    the host (such as an MCP tool call) enforces a per-call time limit.

    ``keep_scratch=True`` (batch mode) keeps the write tier's scratch schema and the
    module state between calls; finish with ``cleanup()``. Reuse the same module
    object across batch calls (do not re-exec the file).
    """
    # Class-level skipUnless decorators were evaluated at import; re-evaluate flags.
    TestLiveWrite.__unittest_skip__ = not CONFIG["write"]
    TestLiveWrite.__unittest_skip_why__ = "write tier disabled"
    TestLiveCortex.__unittest_skip__ = not CONFIG["cortex"]
    TestLiveCortex.__unittest_skip_why__ = "cortex tier disabled"
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    needles = [only] if isinstance(only, str) else list(only or [])

    def _wanted(test):
        return not needles or any(n in test.id() for n in needles)

    for case in (TestPluginInstall, TestLiveReadOnly, TestLiveWrite, TestLiveCortex):
        suite.addTests(t for t in loader.loadTestsFromTestCase(case) if _wanted(t))
    setUpModule()
    STATE["keep_scratch"] = keep_scratch
    try:
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=verbosity).run(suite)
    finally:
        if not keep_scratch:
            tearDownModule()
    print(
        f"E2E summary: run={result.testsRun} failures={len(result.failures)} "
        f"errors={len(result.errors)} skipped={len(result.skipped)}"
    )
    return result


if __name__ == "__main__":
    run()
