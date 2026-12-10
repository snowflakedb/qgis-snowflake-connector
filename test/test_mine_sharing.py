"""Tests for mine-maps batch 5 (shared styles and Snowflake project storage).

Pure tests run without QGIS and use fake executors / a folder-backed stage.
QGIS-gated tests use memory layers and a temp folder, so no Snowflake
connection is needed.
"""

from __future__ import annotations

import io
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_grid.sharing import location, project_store, style_store  # noqa: E402
from local_grid.styles import registry  # noqa: E402

try:
    from qgis.core import QgsApplication

    _HAS_QGIS = True
except Exception:  # pragma: no cover
    _HAS_QGIS = False

IDENTITY = ("MINE_DB", "OPS", "DRILL_HOLES", "GEOM")
LOCATION = "MINE_DB.SHARED"

GOOD_QML = (
    "<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>"
    '<qgis version="3.44.0"><renderer-v2 type="singleSymbol"/></qgis>'
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _load_plugin_package():
    """Import the plugin as package ``sfplug`` with Snowflake-dependent modules stubbed.

    ``service`` and ``helpers.utils`` pull in ``snowflake.connector``, which is
    not installed in CI; the sharing UI and style hooks only need the stubbed
    names below.
    """
    import importlib
    import importlib.util
    import types

    if "sfplug.local_grid.sharing.ui" in sys.modules:
        return sys.modules["sfplug"]
    spec = importlib.util.spec_from_file_location(
        "sfplug", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules["sfplug"] = package
    spec.loader.exec_module(package)

    service = types.ModuleType("sfplug.local_grid.sharing.service")
    service.STORES = {}
    service.AUTO_DEFAULT = {}
    service.layer_style_store = lambda layer: service.STORES.get(layer.name())
    service.style_store_for_uri = lambda uri: service.STORES.get(uri)
    service.auto_default_enabled = lambda connection: service.AUTO_DEFAULT.get(connection, False)
    service.connection_names = lambda: []
    sys.modules[service.__name__] = service

    utils = types.ModuleType("sfplug.helpers.utils")
    utils.decodeUri = lambda uri: {"connection_name": "conn"}
    utils.connection_uri_token = lambda *a, **k: ""
    utils.encode_uri_filter_value = lambda *a, **k: ""
    sys.modules[utils.__name__] = utils

    provider = types.ModuleType("sfplug.providers.sf_vector_data_provider")
    provider.SFVectorDataProvider = type(
        "SFVectorDataProvider",
        (),
        {
            "providerKey": staticmethod(lambda: "snowflakedb"),
            "description": staticmethod(lambda: "Snowflake"),
            "createProvider": staticmethod(lambda *a, **k: None),
        },
    )
    sys.modules[provider.__name__] = provider

    importlib.import_module("sfplug.local_grid.sharing.ui")
    return package


class TestLocation(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(location.parse_location("DB.SCH"), ("DB", "SCH"))
        self.assertEqual(location.qualify("DB.SCH", "T"), "DB.SCH.T")

    def test_rejects_bad_locations(self):
        for bad in ("", "DB", "DB.SCH.X", 'DB."S"', "DB.SC H", "DB.S;DROP"):
            with self.assertRaises(ValueError, msg=bad):
                location.parse_location(bad)


class TestQmlValidation(unittest.TestCase):
    def test_accepts_plain_style_and_bundled_styles(self):
        self.assertEqual(style_store.validate_qml(GOOD_QML), GOOD_QML)
        for meta in registry.list_styles():
            qml = pathlib.Path(registry.qml_path(meta["id"])).read_text(encoding="utf-8")
            style_store.validate_qml(qml)

    def test_rejects_empty_non_xml_and_wrong_root(self):
        for bad in ("", "   ", "not xml", "<other/>"):
            with self.assertRaises(ValueError, msg=bad):
                style_store.validate_qml(bad)

    def test_rejects_oversized(self):
        big = "<qgis>" + "x" * style_store.MAX_QML_BYTES + "</qgis>"
        with self.assertRaises(ValueError):
            style_store.validate_qml(big)

    def test_rejects_entities(self):
        with self.assertRaises(ValueError):
            style_store.validate_qml('<!DOCTYPE qgis [<!ENTITY a "b">]><qgis>&a;</qgis>')

    def test_rejects_actions_and_scripted_widgets(self):
        cases = [
            '<qgis><attributeactions><actionsetting type="1" action="import os"/></attributeactions></qgis>',
            "<qgis><editforminitcode>import os</editforminitcode></qgis>",
            "<qgis><editforminitfilepath>x.py</editforminitfilepath></qgis>",
            "<qgis><editforminituseCode>1</editforminituseCode></qgis>",
            "<qgis><attributeEditorForm><attributeEditorQmlElement/></attributeEditorForm></qgis>",
            "<qgis><attributeEditorHtmlElement/></qgis>",
        ]
        for qml in cases:
            with self.assertRaises(ValueError, msg=qml):
                style_store.validate_qml(qml)

    def test_rejects_map_tips_and_virtual_fields(self):
        cases = [
            '<qgis><mapTip enabled="1">[% "n" %]</mapTip></qgis>',
            "<qgis><mapTip>hello</mapTip></qgis>",
            (
                "<qgis><expressionfields>"
                '<field name="v" expression="upper(&quot;n&quot;)"/>'
                "</expressionfields></qgis>"
            ),
        ]
        for qml in cases:
            with self.assertRaises(ValueError, msg=qml):
                style_store.validate_qml(qml)

    def test_empty_init_code_elements_are_allowed(self):
        style_store.validate_qml(
            "<qgis><editforminitcode></editforminitcode>"
            "<editforminituseCode>0</editforminituseCode></qgis>"
        )
        # QGIS always emits an empty enabled mapTip; that must stay allowed.
        style_store.validate_qml(
            '<qgis><mapTip enabled="1"></mapTip><expressionfields/></qgis>'
        )

    def test_style_name_rules(self):
        self.assertEqual(style_store.validate_style_name("  Over-under  "), "Over-under")
        for bad in ("", "  ", "x" * 129, "a\nb"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                style_store.validate_style_name(bad)


class TestStyleSql(unittest.TestCase):
    def test_setup_ddl(self):
        statements = style_store.setup_statements(LOCATION)
        self.assertEqual(statements[0], "CREATE SCHEMA IF NOT EXISTS MINE_DB.SHARED")
        self.assertIn("CREATE TABLE IF NOT EXISTS MINE_DB.SHARED.QGIS_LAYER_STYLES", statements[1])
        for column in ("QML", "SLD", "OWNER", "UPDATED_AT", "IS_DEFAULT", "GEOM_COLUMN"):
            self.assertIn(column, statements[1])

    def test_save_statements_default_clears_other_defaults_first(self):
        statements = style_store.save_statements(
            LOCATION, IDENTITY, "Std", GOOD_QML, description="d", use_as_default=True
        )
        self.assertEqual(len(statements), 2)
        self.assertTrue(statements[0].startswith("UPDATE MINE_DB.SHARED.QGIS_LAYER_STYLES"))
        self.assertIn("STYLE_NAME <> 'Std'", statements[0])
        self.assertTrue(statements[1].startswith("MERGE INTO"))
        self.assertIn("IS_DEFAULT = TRUE", statements[1])

    def test_save_statements_non_default_keeps_default_flag(self):
        statements = style_store.save_statements(LOCATION, IDENTITY, "Std", GOOD_QML)
        self.assertEqual(len(statements), 1)
        self.assertIn("IS_DEFAULT = IS_DEFAULT", statements[0])

    def test_literals_are_escaped(self):
        statements = style_store.save_statements(
            LOCATION, ("DB", "S", "T'; DROP TABLE X;--", "G"), "O'Brien\\", GOOD_QML
        )
        merge = statements[-1]
        self.assertIn("'T''; DROP TABLE X;--'", merge)
        self.assertIn("'O''Brien\\\\'", merge)

    def test_save_rejects_bad_qml_before_building_sql(self):
        with self.assertRaises(ValueError):
            style_store.save_statements(LOCATION, IDENTITY, "x", "<qgis><actionsetting/></qgis>")

    def test_selects_filter_on_table_identity(self):
        for sql in (
            style_store.select_default_sql(LOCATION, IDENTITY),
            style_store.select_named_sql(LOCATION, IDENTITY, "Std"),
            style_store.select_by_id_sql(LOCATION, IDENTITY, "7"),
            style_store.list_sql(LOCATION, IDENTITY),
            style_store.delete_sql(LOCATION, IDENTITY, "7"),
        ):
            self.assertIn("SOURCE_DATABASE = 'MINE_DB'", sql)
            self.assertIn("TABLE_NAME = 'DRILL_HOLES'", sql)
            self.assertIn("GEOM_COLUMN = 'GEOM'", sql)

    def test_style_id_must_be_an_integer(self):
        with self.assertRaises(ValueError):
            style_store.select_by_id_sql(LOCATION, IDENTITY, "1 OR 1=1")


class FakeStyleExecutor:
    def __init__(self, rows=None):
        self.statements = []
        self.rows = rows or []

    def __call__(self, sql):
        self.statements.append(sql)
        return self.rows if sql.lstrip().upper().startswith("SELECT") else []


class TestStyleStore(unittest.TestCase):
    def _store(self, rows=None):
        executor = FakeStyleExecutor(rows)
        return style_store.StyleStore(executor, LOCATION, *IDENTITY), executor

    def test_save_runs_statements_in_order(self):
        store, executor = self._store()
        store.save("Std", GOOD_QML, use_as_default=True)
        self.assertTrue(executor.statements[0].startswith("UPDATE"))
        self.assertTrue(executor.statements[1].startswith("MERGE"))

    def test_default_returns_record(self):
        row = (5, "Std", "desc", "ANA", "2026-01-01 10:00:00.000", True, GOOD_QML)
        store, _ = self._store([row])
        record = store.default()
        self.assertEqual((record.style_id, record.name, record.owner), ("5", "Std", "ANA"))
        self.assertTrue(record.is_default)
        self.assertEqual(record.qml, GOOD_QML)

    def test_default_none_when_missing(self):
        store, _ = self._store([])
        self.assertIsNone(store.default())

    def test_loaded_qml_is_revalidated(self):
        row = (5, "Evil", "", "X", "", False, "<qgis><actionsetting/></qgis>")
        store, _ = self._store([row])
        with self.assertRaises(ValueError):
            store.named("Evil")

    def test_list_and_exists(self):
        row = (5, "Std", "", "ANA", "t", True)
        store, _ = self._store([row])
        self.assertEqual([r.name for r in store.list()], ["Std"])
        self.assertTrue(store.exists("5"))
        self.assertFalse(store.exists("6"))


class TestProjectUri(unittest.TestCase):
    def test_round_trip(self):
        uri = project_store.build_uri("My conn", LOCATION, "Pit 1 & blast #2")
        self.assertTrue(uri.startswith("snowflake://My%20conn/MINE_DB/SHARED/"))
        parsed = project_store.parse_uri(uri)
        self.assertEqual(
            (parsed.connection, parsed.database, parsed.schema, parsed.name),
            ("My conn", "MINE_DB", "SHARED", "Pit 1 & blast #2"),
        )

    def test_slash_in_name_is_rejected(self):
        with self.assertRaises(ValueError):
            project_store.build_uri("c", LOCATION, "a/b")

    def test_parse_name_with_spaces(self):
        uri = project_store.build_uri("c", LOCATION, "Pit 1")
        self.assertEqual(project_store.parse_uri(uri).name, "Pit 1")

    def test_folder_uri_has_no_name(self):
        parsed = project_store.parse_uri(project_store.build_uri("c", LOCATION))
        self.assertEqual(parsed.name, "")
        self.assertEqual(parsed.location, LOCATION)

    def test_invalid_uris(self):
        for bad in ("", "file:///x", "snowflake://c", "snowflake://c/DB", "snowflake://c/D B/S/p"):
            with self.assertRaises(ValueError, msg=bad):
                project_store.parse_uri(bad)

    def test_uri_never_carries_credentials(self):
        uri = project_store.build_uri("prod", LOCATION, "p")
        self.assertNotIn("@", uri)
        self.assertNotIn("password", uri.lower())


QGS_WITH_AUTHCFG = (
    '<qgis><projectlayers><maplayer><datasource>authcfg=abc123 sql_query= schema_name=OPS '
    "table_name=HOLES srid=0</datasource></maplayer>"
    "<maplayer><datasource>authcfg=zzz999 url=x</datasource></maplayer>"
    "</projectlayers></qgis>"
)


def _qgz(qgs_text: str, extra: bool = True) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("project.qgs", qgs_text)
        if extra:
            z.writestr("project_styles.db", b"\x00\x01binary")
    return out.getvalue()


def _resolve(config_id):
    return {"abc123": "Mine prod & test"}.get(config_id)


class TestProjectHygiene(unittest.TestCase):
    def test_finds_secrets_without_returning_values(self):
        xml = (
            "<datasource>host=x password='hunter2' user=a</datasource>"
            "<datasource>url=https://s/x?X-Amz-Signature=deadbeef&amp;a=b</datasource>"
            "<datasource>token=abcdef</datasource>"
        )
        found = project_store.find_secrets(xml)
        self.assertEqual(found, ["password", "token", "x-amz-signature"])
        self.assertNotIn("hunter2", " ".join(found))

    def test_xml_escaped_quotes_are_caught(self):
        self.assertEqual(
            project_store.find_secrets("<d>password=&apos;pw&apos;</d>"), ["password"]
        )

    def test_clean_project_has_no_secrets(self):
        self.assertEqual(project_store.find_secrets(QGS_WITH_AUTHCFG), [])
        self.assertEqual(
            project_store.find_secrets(
                '<Option name="password" value=""/><datasource>snowflake-imagery://prod/item1</datasource>'
            ),
            [],
        )

    def test_authcfg_rewritten_to_connection_name_when_resolvable(self):
        out = project_store.rewrite_authcfg(QGS_WITH_AUTHCFG, _resolve)
        self.assertIn("connection_name=Mine prod &amp; test sql_query=", out)
        self.assertNotIn("abc123", out)
        self.assertIn("authcfg=zzz999", out)  # unresolved ids belong to other layers

    def test_sanitize_qgz_rewrites_and_keeps_other_members(self):
        data = project_store.sanitize_project_bytes(_qgz(QGS_WITH_AUTHCFG), _resolve)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertIn("connection_name=", z.read("project.qgs").decode())
            self.assertEqual(z.read("project_styles.db"), b"\x00\x01binary")

    def test_sanitize_rejects_secrets_in_qgz_and_plain_qgs(self):
        bad = QGS_WITH_AUTHCFG.replace("srid=0", "password=pw")
        with self.assertRaises(project_store.ProjectSecretsError):
            project_store.sanitize_project_bytes(_qgz(bad), _resolve)
        with self.assertRaises(project_store.ProjectSecretsError):
            project_store.sanitize_project_bytes(bad.encode(), _resolve)

    def test_sanitize_rejects_oversized(self):
        original = project_store.MAX_PROJECT_BYTES
        project_store.MAX_PROJECT_BYTES = 10
        try:
            with self.assertRaises(ValueError):
                project_store.sanitize_project_bytes(b"x" * 11, _resolve)
        finally:
            project_store.MAX_PROJECT_BYTES = original


class TestWriteCheck(unittest.TestCase):
    def test_decisions(self):
        c = project_store.check_write
        self.assertEqual(c(None, None), project_store.WRITE_NEW)
        self.assertEqual(c(None, "t1"), project_store.WRITE_NEW)
        self.assertEqual(c("t1", "t1"), project_store.WRITE_OK)
        self.assertEqual(c("t2", "t1"), project_store.WRITE_STALE)
        self.assertEqual(c("t1", None), project_store.WRITE_EXISTS)


class FakeCatalog:
    """Emulates the catalog statements the store issues."""

    def __init__(self):
        self.rows = {}  # name -> [file_id, owner, size, updated]
        self.tick = 0
        self.statements = []

    def __call__(self, sql):
        self.statements.append(sql)
        text = " ".join(sql.split())
        if text.startswith("SELECT PROJECT_NAME"):
            return [(n,) for n in sorted(self.rows)]
        if text.startswith("SELECT FILE_ID"):
            name = re.search(r"PROJECT_NAME = '((?:[^']|'')*)'", text).group(1).replace("''", "'")
            row = self.rows.get(name)
            return [tuple(row)] if row else []
        if text.startswith("MERGE INTO"):
            name, file_id = re.search(
                r"VALUES \('((?:[^']|'')*)', '([^']*)'", text
            ).groups()
            size = int(re.search(r"(\d+), CURRENT_TIMESTAMP\(\)\)$", text).group(1))
            name = name.replace("''", "'")
            self.tick += 1
            existing = self.rows.get(name)
            self.rows[name] = [existing[0] if existing else file_id, "ANA", size, f"t{self.tick}"]
            return []
        if text.startswith("DELETE"):
            name = re.search(r"PROJECT_NAME = '((?:[^']|'')*)'", text).group(1)
            self.rows.pop(name.replace("''", "'"), None)
            return []
        if text.startswith("UPDATE"):
            new, old = re.findall(r"PROJECT_NAME = '((?:[^']|'')*)'", text)
            self.tick += 1
            row = self.rows.pop(old.replace("''", "'"))
            row[3] = f"t{self.tick}"
            self.rows[new.replace("''", "'")] = row
            return []
        raise AssertionError(f"unexpected SQL: {sql}")


class FolderStage:
    def __init__(self, folder):
        self.folder = folder

    def put(self, local_path):
        shutil.copyfile(local_path, os.path.join(self.folder, os.path.basename(local_path)))

    def get(self, file_name, dest_dir):
        target = os.path.join(dest_dir, file_name)
        shutil.copyfile(os.path.join(self.folder, file_name), target)
        return target

    def remove(self, file_name):
        os.remove(os.path.join(self.folder, file_name))


class TestProjectStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.catalog = FakeCatalog()
        self.store = project_store.ProjectStore(
            self.catalog, FolderStage(self._tmp.name), LOCATION
        )

    def test_write_read_round_trip(self):
        info = self.store.write("Pit 1", b"qgz-bytes")
        self.assertEqual(info.size_bytes, 9)
        data, read_info = self.store.read("Pit 1")
        self.assertEqual(data, b"qgz-bytes")
        self.assertEqual(read_info.updated_at, info.updated_at)
        self.assertEqual(self.store.list(), ["Pit 1"])

    def test_overwrite_reuses_file_and_bumps_updated_at(self):
        first = self.store.write("p", b"v1")
        second = self.store.write("p", b"v2")
        self.assertEqual(first.file_id, second.file_id)
        self.assertNotEqual(first.updated_at, second.updated_at)
        self.assertEqual(self.store.read("p")[0], b"v2")
        self.assertEqual(len(os.listdir(self._tmp.name)), 1)

    def test_names_with_quotes_are_safe(self):
        self.store.write("O'Brien's pit", b"x")
        self.assertEqual(self.store.read("O'Brien's pit")[0], b"x")

    def test_rename_only_touches_catalog(self):
        self.store.write("a", b"x")
        files = os.listdir(self._tmp.name)
        self.assertTrue(self.store.rename("a", "b"))
        self.assertEqual(os.listdir(self._tmp.name), files)
        self.assertEqual(self.store.list(), ["b"])
        self.assertEqual(self.store.read("b")[0], b"x")

    def test_rename_refuses_existing_target_and_missing_source(self):
        self.store.write("a", b"1")
        self.store.write("b", b"2")
        self.assertFalse(self.store.rename("a", "b"))
        self.assertFalse(self.store.rename("zzz", "c"))

    def test_remove(self):
        self.store.write("a", b"x")
        self.assertTrue(self.store.remove("a"))
        self.assertFalse(self.store.remove("a"))
        self.assertEqual(os.listdir(self._tmp.name), [])
        self.assertEqual(self.store.list(), [])

    def test_read_missing_raises(self):
        with self.assertRaises(FileNotFoundError):
            self.store.read("nope")

    def test_stale_overwrite_detected_through_catalog(self):
        info = self.store.write("p", b"v1")
        opened = info.updated_at
        self.store.write("p", b"someone else")  # colleague saves
        decision = project_store.check_write(self.store.info("p").updated_at, opened)
        self.assertEqual(decision, project_store.WRITE_STALE)


class TestStageSql(unittest.TestCase):
    def test_put_get_remove_statements(self):
        seen = []
        stage = project_store.SnowflakeStage(lambda sql: seen.append(sql) or [], LOCATION)
        stage.put("/tmp/abc.qgz")
        stage.get("abc.qgz", "/tmp/out")
        stage.remove("abc.qgz")
        self.assertEqual(
            seen[0],
            "PUT 'file:///tmp/abc.qgz' @MINE_DB.SHARED.QGIS_PROJECTS "
            "AUTO_COMPRESS = FALSE OVERWRITE = TRUE",
        )
        self.assertEqual(
            seen[1], "GET '@MINE_DB.SHARED.QGIS_PROJECTS/abc.qgz' 'file:///tmp/out/'"
        )
        self.assertEqual(seen[2], "REMOVE '@MINE_DB.SHARED.QGIS_PROJECTS/abc.qgz'")

    def test_setup_ddl(self):
        statements = project_store.setup_statements(LOCATION)
        self.assertIn("CREATE STAGE IF NOT EXISTS MINE_DB.SHARED.QGIS_PROJECTS", statements[1])
        self.assertIn("QGIS_PROJECT_CATALOG", statements[2])


class TestWiring(unittest.TestCase):
    def test_provider_overrides_style_hooks(self):
        text = _read("providers/sf_metadata_provider.py")
        for name in (
            "def saveStyle",
            "def loadStyle",
            "def loadStoredStyle",
            "def getStyleById",
            "def styleExists",
            "def deleteStyleById",
        ):
            self.assertIn(name, text)
        self.assertNotIn("def listStyles", text)

    def test_data_provider_advertises_save_only(self):
        text = _read("providers/sf_vector_data_provider.py")
        self.assertIn("def styleStorageCapabilities", text)
        self.assertIn("SaveToDatabase", text)
        self.assertNotIn("LoadFromDatabase", text)

    def test_plugin_registers_and_unregisters_storage_with_mine_grids(self):
        text = _read("qgis_snowflake_connector.py")
        self.assertIn("_set_project_storage(local_grid_crs.is_enabled())", text)
        self.assertIn("self._set_project_storage(enabled)", text)
        self.assertIn("self._set_project_storage(False)", text)
        self.assertIn("apply_default_styles", text)
        self.assertIn("ProjectLoadTracker", text)
        self.assertIn("open_sharing_setup", text)
        self.assertIn("share_project_template", text)

    def test_apply_style_dialog_has_shared_buttons(self):
        text = _read("local_grid/mine_maps_ui.py")
        self.assertIn("Save to Snowflake...", text)
        self.assertIn("Load shared style...", text)

    def test_sharing_doc_and_sql_exist(self):
        for rel in ("doc/mine-maps-sharing-spike.md", "doc/mine-maps-sharing-setup.sql",
                    "doc/mine-maps-web-options.md"):
            self.assertTrue((ROOT / rel).exists(), rel)
        sql = _read("doc/mine-maps-sharing-setup.sql")
        for name in ("QGIS_LAYER_STYLES", "QGIS_PROJECTS", "QGIS_PROJECT_CATALOG"):
            self.assertIn(name, sql)


@unittest.skipUnless(_HAS_QGIS, "QGIS not available")
class TestQgisSharing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QgsApplication.instance()
        cls._owns_app = cls._app is None
        if cls._owns_app:
            cls._app = QgsApplication([], False)
            cls._app.initQgis()

    @classmethod
    def tearDownClass(cls):
        if cls._owns_app:
            cls._app.exitQgis()

    def test_style_round_trip_through_import_named_style(self):
        from qgis.core import QgsVectorLayer
        from qgis.PyQt.QtXml import QDomDocument

        source = QgsVectorLayer("Point?crs=epsg:4326&field=DEVIATION:double", "a", "memory")
        document = QDomDocument()
        source.exportNamedStyle(document)
        qml = style_store.validate_qml(document.toString())

        rows = [(1, "Std", "", "ANA", "t", True, qml)]
        store = style_store.StyleStore(FakeStyleExecutor(rows), LOCATION, *IDENTITY)
        record = store.default()

        target = QgsVectorLayer("Point?crs=epsg:4326&field=DEVIATION:double", "b", "memory")
        loaded = QDomDocument()
        self.assertTrue(loaded.setContent(record.qml))
        ok, message = target.importNamedStyle(loaded)
        self.assertTrue(ok, message)

    def test_project_storage_round_trip_with_folder_stage(self):
        from qgis.core import QgsApplication as App
        from qgis.core import QgsProject, QgsProjectStorage

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        catalog = FakeCatalog()
        store = project_store.ProjectStore(catalog, FolderStage(tmp.name), LOCATION)

        class FakeSnowflakeStorage(QgsProjectStorage):
            def type(self):
                return "fakesnowflake"

            def isSupportedUri(self, uri):
                return uri.startswith("fakesnowflake://")

            def writeProject(self, uri, device, context):
                data = project_store.sanitize_project_bytes(bytes(device.readAll()), _resolve)
                store.write(uri.rsplit("/", 1)[1], data)
                return True

            def readProject(self, uri, device, context):
                data, _info = store.read(uri.rsplit("/", 1)[1])
                device.write(data)
                device.seek(0)
                return True

        storage = FakeSnowflakeStorage()
        registry = App.projectStorageRegistry()
        registry.registerProjectStorage(storage)
        try:
            project = QgsProject()
            project.setTitle("shared title")
            self.assertTrue(project.write("fakesnowflake://c/DB/S/pit"), project.error())
            self.assertEqual(store.list(), ["pit"])
            data, _ = store.read("pit")
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(data)))

            reopened = QgsProject()
            self.assertTrue(reopened.read("fakesnowflake://c/DB/S/pit"))
            self.assertEqual(reopened.title(), "shared title")
        finally:
            registry.unregisterProjectStorage(storage)

    def _write_project_with_layer(self, tmp):
        from qgis.core import (
            QgsCoordinateTransformContext,
            QgsProject,
            QgsVectorFileWriter,
            QgsVectorLayer,
        )

        memory = QgsVectorLayer("Point?crs=epsg:4326", "m", "memory")
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        gpkg = os.path.join(tmp, "a.gpkg")
        QgsVectorFileWriter.writeAsVectorFormatV3(
            memory, gpkg, QgsCoordinateTransformContext(), options
        )
        project = QgsProject()
        project.addMapLayer(QgsVectorLayer(gpkg, "a", "ogr"))
        path = os.path.join(tmp, "t.qgz")
        self.assertTrue(project.write(path))
        return path

    def test_load_tracker_separates_project_load_from_interactive_add(self):
        from qgis.core import QgsProject, QgsVectorLayer

        _load_plugin_package()
        from sfplug.local_grid.sharing.load_tracker import ProjectLoadTracker

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = self._write_project_with_layer(tmp.name)

        project = QgsProject()
        tracker = ProjectLoadTracker(project)
        seen = []
        project.layersAdded.connect(lambda layers: seen.append(tracker.loading))
        self.assertTrue(project.read(path))
        self.assertEqual(seen, [True])
        self.assertFalse(tracker.loading)

        project.addMapLayer(QgsVectorLayer("Point?crs=epsg:4326", "z", "memory"))
        self.assertEqual(seen, [True, False])

        tracker.disconnect()
        tracker.disconnect()  # idempotent

    def test_apply_default_styles_with_fake_store(self):
        from qgis.core import QgsVectorLayer
        from qgis.PyQt.QtXml import QDomDocument

        _load_plugin_package()
        from sfplug.local_grid.sharing import service, ui

        source = QgsVectorLayer("Point?crs=epsg:4326&field=DEVIATION:double", "src", "memory")
        document = QDomDocument()
        source.exportNamedStyle(document)
        qml = style_store.validate_qml(document.toString())
        rows = [(1, "Std", "", "ANA", "t", True, qml)]
        store = style_store.StyleStore(FakeStyleExecutor(rows), LOCATION, *IDENTITY)

        def new_layer():
            layer = QgsVectorLayer("Point?crs=epsg:4326&field=DEVIATION:double", "t", "memory")
            self.assertTrue(layer.isValid())
            layer.repainted = 0
            layer.triggerRepaint = lambda: setattr(layer, "repainted", layer.repainted + 1)
            return layer

        service.STORES.clear()
        service.AUTO_DEFAULT.clear()
        self.addCleanup(service.STORES.clear)
        self.addCleanup(service.AUTO_DEFAULT.clear)

        layer = new_layer()
        ui.apply_default_styles([layer])  # no store: untouched
        self.assertEqual(layer.repainted, 0)

        service.STORES["t"] = store
        ui.apply_default_styles([layer])  # connection not opted in
        self.assertEqual(layer.repainted, 0)

        service.AUTO_DEFAULT["conn"] = True
        ui.apply_default_styles([layer], project_loading=True)  # project load: skipped
        self.assertEqual(layer.repainted, 0)
        ui.apply_default_styles([layer])
        self.assertEqual(layer.repainted, 1)

    def test_open_project_file_is_the_saved_local_project(self):
        from qgis.core import QgsProject

        _load_plugin_package()
        from sfplug.local_grid.sharing import ui

        project = QgsProject.instance()
        original = project.fileName()
        self.addCleanup(project.setFileName, original)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = os.path.join(tmp.name, "pit.qgz")
        with open(saved, "wb") as handle:
            handle.write(b"x")

        project.setFileName(saved)
        self.assertEqual(ui.open_project_file(), saved)
        project.setFileName(os.path.join(tmp.name, "missing.qgz"))
        self.assertEqual(ui.open_project_file(), "")
        project.setFileName("")
        self.assertEqual(ui.open_project_file(), "")

    def test_apply_default_styles_never_raises(self):
        from qgis.core import QgsVectorLayer

        _load_plugin_package()
        from sfplug.local_grid.sharing import service, ui

        class Broken:
            def default(self):
                raise RuntimeError("no connection")

        service.STORES["t"] = Broken()
        service.AUTO_DEFAULT["conn"] = True
        self.addCleanup(service.STORES.clear)
        self.addCleanup(service.AUTO_DEFAULT.clear)
        ui.apply_default_styles([QgsVectorLayer("Point?crs=epsg:4326", "t", "memory")])

    def test_metadata_provider_style_hooks_call_the_store(self):
        from unittest import mock

        _load_plugin_package()
        from sfplug.local_grid import crs_resolver
        from sfplug.local_grid.sharing import service
        from sfplug.providers.sf_metadata_provider import SFMetadataProvider

        rows = [(7, "Std", "", "ANA", "t", True, GOOD_QML)]
        store = style_store.StyleStore(FakeStyleExecutor(rows), LOCATION, *IDENTITY)
        service.STORES["uri"] = store
        service.AUTO_DEFAULT["conn"] = True
        self.addCleanup(service.STORES.clear)
        self.addCleanup(service.AUTO_DEFAULT.clear)
        provider = SFMetadataProvider()

        with mock.patch.object(crs_resolver, "is_enabled", return_value=True):
            self.assertEqual(provider.loadStyle("uri", ""), GOOD_QML)
            self.assertEqual(provider.loadStoredStyle("uri", "", ""), (GOOD_QML, "Std", ""))
            self.assertEqual(provider.getStyleById("uri", "7", ""), GOOD_QML)
            self.assertEqual(provider.styleExists("uri", "7"), (True, ""))
            self.assertEqual(provider.styleExists("uri", "99"), (False, ""))
            service.AUTO_DEFAULT["conn"] = False  # opt-out silences implicit loads
            self.assertEqual(provider.loadStyle("uri", ""), "")
        with mock.patch.object(crs_resolver, "is_enabled", return_value=False):
            self.assertEqual(provider.getStyleById("uri", "7", ""), "")


if __name__ == "__main__":
    unittest.main()
