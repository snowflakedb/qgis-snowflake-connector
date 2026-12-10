# coding=utf-8
"""Pure-Python tests for Snowflake pushdown optimizations."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestGeoTypeDiscoverySample(unittest.TestCase):
    def test_sample_constant_and_query_shape(self):
        content = (ROOT / "helpers" / "data_base.py").read_text(encoding="utf-8")
        self.assertIn("GEO_TYPE_DISCOVERY_SAMPLE_ROWS = 5_000", content)
        self.assertIn("SAMPLE (", content)
        self.assertIn("def get_geo_types_from_geo_json_column", content)


class TestH3ViewportHelpers(unittest.TestCase):
    def test_coverage_heuristic_and_predicate_in_source(self):
        content = (ROOT / "providers" / "sf_feature_iterator.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("def _should_use_h3_coverage", content)
        self.assertIn("def _h3_viewport_predicate", content)
        self.assertIn("H3_COVERAGE_STRINGS", content)
        self.assertIn("H3_COVERAGE(", content)
        self.assertIn("ARRAY_CONTAINS", content)
        self.assertIn("_h3_viewport_predicate(", content)


class TestFilterTempTableHelper(unittest.TestCase):
    def test_helpers_exist(self):
        content = (ROOT / "helpers" / "filter_temp_table.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("def create_filter_temp_table", content)
        self.assertIn("CREATE TEMPORARY TABLE", content)
        self.assertIn("execute_query_with_params", content)
        self.assertIn("def drop_filter_temp_table", content)
        self.assertIn("def filter_temp_subquery", content)

    def test_dialog_offers_temp_table(self):
        dialog = (ROOT / "dialogs" / "sf_spatial_filter_dialog.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("_offer_temp_table_upload", dialog)
        self.assertIn("_use_temp_table", dialog)
        self.assertIn("temp_table", dialog)


class TestImportCtasAndFetchmany(unittest.TestCase):
    def test_import_has_ctas_and_fetchmany(self):
        content = (ROOT / "processing" / "import_from_snowflake.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("OUTPUT_TABLE", content)
        self.assertIn("CREATE OR REPLACE TABLE", content)
        self.assertIn("fetchmany", content)
        self.assertIn("IMPORT_FETCHMANY_SIZE", content)

    def test_h3_extent_uses_cell_to_point(self):
        content = (ROOT / "providers" / "sf_vector_data_provider.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("H3_CELL_TO_POINT", content)
        self.assertIn("_h3_trusted", content)
        self.assertIn("H3_GET_RESOLUTION", content)
        self.assertIn("H3_COVERAGE", (ROOT / "providers" / "sf_feature_iterator.py").read_text(encoding="utf-8"))


class TestSpatialPredicateFromExpr(unittest.TestCase):
    def test_from_expr_helper(self):
        content = (ROOT / "helpers" / "spatial_predicate.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("def build_spatial_predicate_from_expr", content)


class TestDataProvidersDoc(unittest.TestCase):
    def test_no_local_h3_boundary(self):
        content = (ROOT / "skill" / "data-providers.md").read_text(encoding="utf-8")
        self.assertNotIn("coords = h3.cell_to_boundary", content)
        self.assertIn("no local ``h3.cell_to_boundary``", content)
        self.assertIn("ST_ASWKB(H3_CELL_TO_BOUNDARY", content)
        self.assertIn("H3_CELL_TO_POINT", content)


# --- Behavioral harness: build the real SFFeatureIterator against stubs -------

class _AnyName:
    """Stub namespace: every attribute is its own name (enum-like)."""

    def __getattr__(self, name):
        return name


class _AnyAttrType(type):
    def __getattr__(cls, name):
        return _AnyName()


class _Flag:
    SubsetOfAttributes = 1
    NoGeometry = 2


class _FakeRequest:
    class FilterType:
        FilterNoFilter = "none"
        FilterFid = "fid"
        FilterFids = "fids"
        FilterExpression = "expr"

    Flag = _Flag

    def __init__(self, expression=None, flags=0):
        self._expression = expression
        self._flags = flags

    def destinationCrs(self):
        class _Crs:
            def isValid(self):
                return False

        return _Crs()

    def filterType(self):
        return "expr" if self._expression else "none"

    def filterExpression(self):
        expression = self._expression

        class _Expr:
            def expression(self):
                return expression

        return _Expr()

    def flags(self):
        return self._flags

    def subsetOfAttributes(self):
        return []


class _FakeRect:
    def __init__(self, null=True):
        self._null = null

    def isNull(self):
        return self._null

    def asWktPolygon(self):
        return "POLYGON((0 0,0 1,1 1,1 0,0 0))"

    xMinimum = yMinimum = lambda self: 0.0
    xMaximum = yMaximum = lambda self: 1.0

    def toString(self):
        return "rect"


class _FakeField:
    def __init__(self, name):
        self._name = name

    def name(self):
        return self._name


class _FakeFieldList(list):
    def names(self):
        return [f.name() for f in self]


class _FakeProvider:
    _load_all_rows = False
    _extent_mode = False
    _is_limited_unordered = False
    _features_loaded = False
    _extent_cache_key = None
    _features = []
    _geo_column_type = "GEOGRAPHY"
    _geometry_type = "Polygon"
    _single_geom_layer = False
    _srid = None
    _column_geom = "GEOM"
    _from_clause = "DB.SCH.T"
    _connection_name = "c"
    _context_information = {}
    _schema_name = "SCH"
    _table_name = "T"
    _fields = None

    def __init__(self, **overrides):
        for key, value in overrides.items():
            setattr(self, key, value)
        self.queries = []
        provider = self

        class _Cursor:
            description = [type("D", (), {"name": n})() for n in ("ID", "NAME")]

        class _Manager:
            def execute_query(self, **kwargs):
                provider.queries.append(kwargs["query"])
                return _Cursor()

        self.connection_manager = _Manager()
        self._field_list = _FakeFieldList(_FakeField(n) for n in ("ID", "NAME"))

    def isValid(self):
        return True

    def fields(self):
        return self._field_list

    def get_field_index_by_type(self, _type):
        return []

    def get_geometry_column(self):
        return self._column_geom

    def subsetString(self):
        return ""

    def capabilities(self):
        return 0

    def compiledSubsetString(self):
        return None

    def primary_key(self):
        return "ID"

    def _geometry_type_filter(self):
        return "ST_DIMENSION(GEOM) = 2"


class _FakeCursor:
    def __init__(self, row=None):
        self._row = row
        self.closed = False

    def fetchone(self):
        return self._row

    def close(self):
        self.closed = True


class _FakeManager:
    """Records every statement the plugin helpers send."""

    def __init__(self):
        self.calls = []
        self.row = None

    def _record(self, kind, **kwargs):
        self.calls.append((kind, kwargs))
        return _FakeCursor(self.row)

    def execute_query(self, **kwargs):
        return self._record("query", **kwargs)

    def execute_query_with_params(self, **kwargs):
        return self._record("params", **kwargs)

    def execute_many_with_params(self, **kwargs):
        return self._record("many", **kwargs)


def _install_stubs(testcase):
    """Stub qgis and the heavy plugin modules under an isolated ``sfx``
    package so real helpers can be imported without QGIS / Snowflake."""
    import types

    stub_names = [
        "qgis", "qgis.core", "qgis.PyQt", "qgis.PyQt.QtCore",
    ]
    saved = {n: sys.modules.get(n) for n in stub_names}

    def _restore():
        for name in [n for n in sys.modules if n == "sfx" or n.startswith("sfx.")]:
            del sys.modules[name]
        for name, prev in saved.items():
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev

    testcase.addCleanup(_restore)

    class _Base:
        def __init__(self, request):
            self._base_request = request

        def filterRectToSourceCrs(self, _transform):
            return _FakeRect(null=True)

    class _Any(metaclass=_AnyAttrType):
        pass

    core = types.ModuleType("qgis.core")
    for name in (
        "QgsCoordinateTransform", "QgsCsException", "QgsFeature",
        "QgsGeometry", "QgsWkbTypes", "QgsField",
    ):
        setattr(core, name, type(name, (_Any,), {}))
    core.QgsCoordinateTransform = type(
        "QgsCoordinateTransform",
        (_Any,),
        {"isShortCircuited": lambda self_: True},
    )
    core.QgsVectorDataProvider = type(
        "QgsVectorDataProvider",
        (),
        {"Capability": type("Capability", (), {"ChangeAttributeValues": 1})},
    )
    core.QgsAbstractFeatureIterator = _Base
    core.QgsFeatureRequest = _FakeRequest
    core.QgsMessageLog = type(
        "QgsMessageLog", (), {"logMessage": staticmethod(lambda *a, **k: None)}
    )
    core.Qgis = type("Qgis", (_Any,), {"QGIS_VERSION_INT": 0})
    qtcore = types.ModuleType("qgis.PyQt.QtCore")
    for name in ("QDate", "QDateTime", "QTime", "QMetaType", "QVariant", "QSettings"):
        setattr(qtcore, name, type(name, (_Any,), {}))
    pyqt = types.ModuleType("qgis.PyQt")
    pyqt.QtCore = qtcore
    qgis = types.ModuleType("qgis")
    qgis.core, qgis.PyQt = core, pyqt
    sys.modules.update(
        {"qgis": qgis, "qgis.core": core, "qgis.PyQt": pyqt,
         "qgis.PyQt.QtCore": qtcore}
    )

    package = types.ModuleType("sfx")
    package.__path__ = [str(ROOT)]
    sys.modules["sfx"] = package

    compiler = types.ModuleType("sfx.helpers.expression_compiler")
    compiler.compile_expression_to_sql = lambda text, fields: f"(NAME = '{text}')"
    manager = types.ModuleType("sfx.managers.sf_connection_manager")
    manager.build_op_tag = lambda *a, **k: ""
    fake_manager = _FakeManager()
    manager.SFConnectionManager = type(
        "SFConnectionManager", (), {"get_instance": staticmethod(lambda: fake_manager)}
    )
    source = types.ModuleType("sfx.providers.sf_feature_source")
    source.SFFeatureSource = type("SFFeatureSource", (), {})
    utils = types.ModuleType("sfx.helpers.utils")
    utils.get_authentification_information = lambda *a, **k: {}
    utils.get_qsettings = lambda *a, **k: None
    data_source = types.ModuleType("sfx.providers.sf_data_source_provider")
    data_source.SFDataProvider = type("SFDataProvider", (), {})
    entity_iterator = types.ModuleType("sfx.entities.sf_feature_iterator")
    entity_iterator.SFFeatureIterator = type("SFFeatureIterator", (), {})
    entities_pkg = types.ModuleType("sfx.entities")
    entities_pkg.__path__ = [str(ROOT / "entities")]
    connector = types.ModuleType("snowflake.connector")
    connector_errors = types.ModuleType("snowflake.connector.errors")
    connector_errors.ProgrammingError = type("ProgrammingError", (Exception,), {})
    connector.cursor = types.SimpleNamespace(
        SnowflakeCursor=_FakeCursor, ResultMetadata=object
    )
    snowflake_pkg = types.ModuleType("snowflake")
    snowflake_pkg.connector = connector
    saved["snowflake"] = sys.modules.get("snowflake")
    saved["snowflake.connector"] = sys.modules.get("snowflake.connector")
    saved["snowflake.connector.errors"] = sys.modules.get("snowflake.connector.errors")
    sys.modules.update(
        {
            "sfx.helpers.expression_compiler": compiler,
            "sfx.helpers.utils": utils,
            "sfx.managers.sf_connection_manager": manager,
            "sfx.providers.sf_feature_source": source,
            "sfx.providers.sf_data_source_provider": data_source,
            "sfx.entities": entities_pkg,
            "sfx.entities.sf_feature_iterator": entity_iterator,
            "snowflake": snowflake_pkg,
            "snowflake.connector": connector,
            "snowflake.connector.errors": connector_errors,
        }
    )
    return fake_manager


def _load_iterator_module(testcase):
    import importlib

    _install_stubs(testcase)
    return importlib.import_module("sfx.providers.sf_feature_iterator")


def _load_data_base(testcase):
    import importlib

    fake_manager = _install_stubs(testcase)
    return importlib.import_module("sfx.helpers.data_base"), fake_manager


class TestFeatureIteratorQueryShape(unittest.TestCase):
    def _final_query(self, request=None, **provider_overrides):
        module = _load_iterator_module(self)
        provider = _FakeProvider(**provider_overrides)
        source = type("S", (), {"get_provider": lambda self_: provider,
                                "_provider": provider})()
        iterator = module.SFFeatureIterator(source, request or _FakeRequest())
        return iterator.final_query

    def test_no_row_number_and_geometry_projected_on_outer_query(self):
        query = self._final_query()
        self.assertNotIn("ROW_NUMBER", query.upper())
        self.assertEqual(
            query,
            "select ID, NAME, ST_ASWKB(sfgeomrawauto) from ("
            "select ID, NAME, GEOM as sfgeomrawauto "
            "from DB.SCH.T where ST_DIMENSION(GEOM) = 2 )",
        )

    def test_sample_runs_on_raw_rows_before_geometry_functions(self):
        query = self._final_query(_is_limited_unordered=True)
        self.assertEqual(
            query,
            "select ID, NAME, ST_ASWKB(sfgeomrawauto) from ("
            "select * from (select ID, NAME, GEOM as sfgeomrawauto "
            "from DB.SCH.T where ST_DIMENSION(GEOM) = 2 ) "
            "SAMPLE (50000 ROWS))",
        )
        raw_part = query[query.index("from (select * from ("):]
        self.assertNotIn("ST_ASWKB", raw_part)

    def test_filter_expression_applies_to_raw_rows(self):
        query = self._final_query(request=_FakeRequest(expression="x"))
        self.assertIn("ST_DIMENSION(GEOM) = 2  and ((NAME = 'x'))", query)
        self.assertNotIn("where (NAME", query.split("from (select")[0])

    def test_h3_boundary_projected_after_sample(self):
        query = self._final_query(
            _geo_column_type="NUMBER", _is_limited_unordered=True,
            _h3_trusted=True,
        )
        self.assertIn("ST_ASWKB(H3_CELL_TO_BOUNDARY(sfgeomrawauto))", query)
        self.assertIn("H3_INT_TO_STRING(sfgeomrawauto)", query)
        self.assertIn("SAMPLE (500000 ROWS)", query)
        raw_part = query[query.index("from (select * from ("):]
        self.assertNotIn("H3_CELL_TO_BOUNDARY", raw_part)

    def test_filtered_request_on_edit_capable_layer_is_served_from_cache(self):
        module = _load_iterator_module(self)
        calls = []

        class _Editable(_FakeProvider):
            def capabilities(self):
                return 1

            def getFeatures(self_, request):
                calls.append(request)
                self_._features_loaded = True
                return iter(())

        provider = _Editable()
        source = type("S", (), {"get_provider": lambda self_: provider,
                                "_provider": provider})()
        iterator = module.SFFeatureIterator(source, _FakeRequest(expression="x"))
        self.assertEqual(len(calls), 1)
        self.assertFalse(hasattr(iterator, "final_query"))
        self.assertEqual(provider.queries, [])

    def test_filtered_request_on_read_only_layer_still_queries_sql(self):
        query = self._final_query(request=_FakeRequest(expression="x"))
        self.assertIn("NAME = 'x'", query)

    def test_single_geom_layer_uses_null_check_without_collection_skip(self):
        module = _load_iterator_module(self)
        provider = _FakeProvider(_single_geom_layer=True)
        source = type("S", (), {"get_provider": lambda self_: provider,
                                "_provider": provider})()
        iterator = module.SFFeatureIterator(source, _FakeRequest())
        self.assertIn("GEOM IS NOT NULL", iterator.final_query)
        self.assertNotIn("ST_DIMENSION", iterator.final_query)
        self.assertFalse(iterator._skip_geometry_collections)

    def test_no_geometry_request_skips_geometry_projection(self):
        query = self._final_query(request=_FakeRequest(flags=_Flag.NoGeometry))
        self.assertNotIn("ST_ASWKB", query)
        self.assertEqual(
            query, "select ID, NAME from DB.SCH.T where ST_DIMENSION(GEOM) = 2 "
        )

    def test_geometry_collection_wkb_detection(self):
        module = _load_iterator_module(self)
        # little-endian GeometryCollection (7), Polygon (3), MultiPolygon (6),
        # ISO PolygonZ (1003) and EWKB-flagged GeometryCollection.
        gc = bytes([1]) + (7).to_bytes(4, "little") + bytes(4)
        poly = bytes([1]) + (3).to_bytes(4, "little") + bytes(4)
        multi = bytes([0]) + (6).to_bytes(4, "big") + bytes(4)
        poly_z = bytes([1]) + (1003).to_bytes(4, "little") + bytes(4)
        gc_z = bytes([1]) + (1007).to_bytes(4, "little") + bytes(4)
        ewkb_gc = bytes([1]) + (0x20000007).to_bytes(4, "little") + bytes(4)
        self.assertTrue(module._is_geometry_collection_wkb(gc))
        self.assertTrue(module._is_geometry_collection_wkb(gc_z))
        self.assertTrue(module._is_geometry_collection_wkb(ewkb_gc))
        self.assertFalse(module._is_geometry_collection_wkb(poly))
        self.assertFalse(module._is_geometry_collection_wkb(multi))
        self.assertFalse(module._is_geometry_collection_wkb(poly_z))
        self.assertFalse(module._is_geometry_collection_wkb(None))


class TestBatchedEditsAndSridLookup(unittest.TestCase):
    CONTEXT = {
        "connection_name": "c", "table_name": "T", "column_geom": "GEOM",
        "primary_key_name": "ID", "schema_name": "SCH",
    }

    def test_geometry_update_is_one_statement_per_chunk(self):
        data_base, manager = _load_data_base(self)
        rows = [(f"POINT({i} 0)", i) for i in range(data_base.EDIT_BATCH_ROWS + 1)]
        self.assertTrue(
            data_base.update_table_geometries(self.CONTEXT, rows, "GEOGRAPHY")
        )
        self.assertEqual(len(manager.calls), 2)
        kind, first = manager.calls[0]
        self.assertEqual(kind, "params")
        self.assertEqual(
            first["query"][: first["query"].index("VALUES")],
            "UPDATE T SET GEOM = TO_GEOGRAPHY(TO_VARCHAR(v.g)) FROM "
            "(SELECT column1 AS pk, column2 AS g FROM ",
        )
        self.assertTrue(first["query"].endswith(") v WHERE T.ID = v.pk"))
        self.assertEqual(first["query"].count("(%s, %s)"), data_base.EDIT_BATCH_ROWS)
        # pk first, WKT second, row after row.
        self.assertEqual(first["params"][:4], (0, "POINT(0 0)", 1, "POINT(1 0)"))
        self.assertEqual(len(manager.calls[1][1]["params"]), 2)

    def test_geometry_update_failure_returns_false(self):
        data_base, manager = _load_data_base(self)

        def boom(**kwargs):
            raise RuntimeError("nope")

        manager.execute_query_with_params = boom
        self.assertFalse(
            data_base.update_table_geometries(self.CONTEXT, [("POINT(0 0)", 1)])
        )

    def test_attribute_update_groups_rows_into_one_statement(self):
        data_base, manager = _load_data_base(self)
        err = data_base.update_table_attributes(
            self.CONTEXT, ["NAME", "POP"], [(1, "a", 10), (2, "b", None)]
        )
        self.assertIsNone(err)
        self.assertEqual(len(manager.calls), 1)
        call = manager.calls[0][1]
        self.assertEqual(
            call["query"],
            "UPDATE T SET NAME = v.c0, POP = v.c1 FROM "
            "(SELECT column1 AS pk, column2 AS c0, column3 AS c1 "
            "FROM VALUES (%s, %s, %s), (%s, %s, %s)) v WHERE T.ID = v.pk",
        )
        self.assertEqual(call["params"], (1, "a", 10, 2, "b", None))

    def test_attribute_update_failure_returns_message(self):
        data_base, manager = _load_data_base(self)

        def boom(**kwargs):
            raise RuntimeError("nope")

        manager.execute_query_with_params = boom
        err = data_base.update_table_attributes(self.CONTEXT, ["NAME"], [(1, "a")])
        self.assertIn("UPDATE failed", err)

    def test_insert_uses_single_executemany(self):
        data_base, manager = _load_data_base(self)
        rows = [("POINT(0 0)", 1), ("POINT(1 1)", 2)]
        self.assertIsNone(
            data_base.insert_table_features(self.CONTEXT, ["GEOM", "ID"], rows)
        )
        self.assertEqual(len(manager.calls), 1)
        kind, call = manager.calls[0]
        self.assertEqual(kind, "many")
        self.assertEqual(call["query"], "INSERT INTO T (GEOM, ID) VALUES (%s, %s)")
        self.assertEqual(call["params_seq"], rows)

    def test_srid_lookups_stop_at_first_row(self):
        data_base, manager = _load_data_base(self)
        manager.row = (4326,)
        context = {"connection_name": "c", "geo_column_name": "GEOM"}
        self.assertEqual(
            data_base.get_srid_from_table_geo_column("GEOM", "T", context), 4326
        )
        self.assertEqual(
            data_base.get_srid_from_sql_query_geo_column("select 1", context), 4326
        )
        for _kind, call in manager.calls:
            self.assertNotIn("ANY_VALUE", call["query"])
            self.assertTrue(call["query"].endswith("IS NOT NULL LIMIT 1"))

    def test_srid_lookup_on_empty_table_returns_none(self):
        data_base, manager = _load_data_base(self)
        manager.row = None
        self.assertIsNone(
            data_base.get_srid_from_table_geo_column(
                "GEOM", "T", {"connection_name": "c"}
            )
        )

    def test_layer_creation_srid_lookup_stops_at_first_row(self):
        content = (ROOT / "helpers" / "layer_creation.py").read_text(encoding="utf-8")
        self.assertNotIn("ANY_VALUE", content)
        self.assertIn("IS NOT NULL LIMIT 1", content)

    def test_connection_manager_has_executemany_helper(self):
        content = (ROOT / "managers" / "sf_connection_manager.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("def execute_many_with_params(", content)
        self.assertIn("cursor.executemany(query, params_seq)", content)


class TestGeometryTypeDimensionFilter(unittest.TestCase):
    def setUp(self):
        self.provider = (ROOT / "providers" / "sf_vector_data_provider.py").read_text(
            encoding="utf-8"
        )

    def test_dimension_map(self):
        content = (ROOT / "helpers" / "mappings.py").read_text(encoding="utf-8")
        self.assertIn("mapping_geometry_type_to_dimension", content)
        for name, dim in (("Point", 0), ("MultiLineString", 1), ("Polygon", 2)):
            self.assertIn(f'"{name}": {dim}', content)

    def test_shared_type_filter_uses_st_dimension(self):
        start = self.provider.index("def _geometry_type_filter(self)")
        end = self.provider.index("\n    def ", start + 1)
        body = self.provider[start:end]
        self.assertIn('f"ST_DIMENSION({qgeom}) = {dimension}"', body)
        # Unknown types keep the escaped GeoJSON fallback.
        self.assertIn("ST_ASGEOJSON(", body)


class TestMinMaxPushdown(unittest.TestCase):
    def setUp(self):
        self.provider = (ROOT / "providers" / "sf_vector_data_provider.py").read_text(
            encoding="utf-8"
        )

    def test_min_max_overrides_run_sql_with_subset_and_cache(self):
        self.assertIn("def minimumValue(self, index: int):", self.provider)
        self.assertIn("def maximumValue(self, index: int):", self.provider)
        self.assertIn('f"SELECT {function}({quote_identifier(field.name())}) "', self.provider)
        self.assertIn("compiledSubsetString()", self.provider)
        self.assertIn("self._minmax_cache[cache_key] = result", self.provider)

    def test_cache_reset_on_reload(self):
        start = self.provider.index("    def reloadData(self):")
        end = self.provider.index("\n    def ", start + 1)
        self.assertIn("self._minmax_cache = {}", self.provider[start:end])

    def test_unsupported_columns_fall_back_to_feature_scan(self):
        self.assertIn("_MINMAX_UNSUPPORTED_TYPE_NAMES", self.provider)
        self.assertIn("return fallback(index)", self.provider)

    def test_geo_and_h3_providers_restrict_rows_like_the_fetch(self):
        self.assertEqual(self.provider.count("def _aggregate_where_parts(self)"), 3)
        self.assertIn("self._h3_where_clause()] + super()", self.provider)

    def test_unique_values_honour_subset_and_type_filters(self):
        start = self.provider.index("    def uniqueValues(self")
        end = self.provider.index("\n    def ", start + 1)
        self.assertIn("self._aggregate_where_parts()", self.provider[start:end])


def _load_bulk_load():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "bulk_load_under_test", ROOT / "helpers" / "bulk_load.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _QtLike:
    """Duck-types QDate/QTime/QDateTime.toString(format)."""

    def __init__(self, text):
        self.text = text
        self.formats = []

    def toString(self, fmt):
        self.formats.append(fmt)
        return self.text


class TestBulkLoad(unittest.TestCase):
    def setUp(self):
        self.mod = _load_bulk_load()

    def test_format_value_rules(self):
        fv = self.mod.format_value
        self.assertIsNone(fv(None, "string"))
        self.assertEqual(fv(12, "string"), "12")
        self.assertEqual(fv(True, "other"), "TRUE")
        self.assertEqual(fv(False, "other"), "FALSE")
        self.assertEqual(fv(3, "other"), "3")
        self.assertEqual(fv(2.5, "other"), "2.5")
        self.assertEqual(fv("it's", "other"), "it's")
        date = _QtLike("2020-01-02")
        self.assertEqual(fv(date, "date"), "2020-01-02")
        self.assertEqual(date.formats, ["yyyy-MM-dd"])
        time_value = _QtLike("10:11:12")
        fv(time_value, "time")
        self.assertEqual(time_value.formats, ["hh:mm:ss"])
        stamp = _QtLike("2020-01-02 10:11:12")
        fv(stamp, "datetime")
        self.assertEqual(stamp.formats, ["yyyy-MM-dd hh:mm:ss"])
        # Snowflake-layer dates are plain str() values.
        self.assertEqual(fv("2020-01-02", "string"), "2020-01-02")

    def test_csv_line_nulls_quotes_and_json(self):
        line = self.mod.csv_line(
            ["abcd", None, 'say "hi",\nnext', '{"a": [1, 2]}', ""]
        )
        self.assertEqual(
            line,
            '"abcd",\\N,"say ""hi"",\nnext","{""a"": [1, 2]}",""\n',
        )

    def test_csv_line_custom_null_token_keeps_literal_backslash_n(self):
        token = self.mod.new_null_token()
        self.assertNotEqual(token, "\\N")
        self.assertEqual(
            self.mod.csv_line(["\\N", None], token), f'"\\N",{token}\n'
        )

    def test_null_token_reaches_csv_and_copy_sql(self):
        import gzip
        import tempfile

        token = self.mod.new_null_token()
        with tempfile.TemporaryDirectory() as tmp:
            paths, _ = self.mod.write_gzip_csv_chunks(
                [["\\N", None]], Path(tmp), null_token=token
            )
            with gzip.open(paths[0], "rt", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), f'"\\N",{token}\n')
        sql = self.mod.build_copy_sql("T", ["A"], ["$1"], "@~/s/", token)
        self.assertIn(f"NULL_IF = ('{token}')", sql)
        self.assertNotIn("\\\\N", sql)
        execute, statements = self._executor(copy_rows=[])
        self.mod.stage_and_copy(
            execute, "T", ["A"], ["$1"], Path("/tmp/x"), null_token=token
        )
        self.assertIn(f"NULL_IF = ('{token}')", statements[1])

    def test_algorithm_uses_per_export_null_token(self):
        content = (ROOT / "qgis_snowflake_connector_algorithm.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("null_token = new_null_token()", content)
        self.assertIn("null_token=null_token", content)

    def test_chunks_roll_over_and_roundtrip(self):
        import gzip
        import tempfile

        rows = ([f"{i:02x}", str(i)] for i in range(5))
        with tempfile.TemporaryDirectory() as tmp:
            paths, total = self.mod.write_gzip_csv_chunks(
                rows, Path(tmp), rows_per_file=2
            )
            self.assertEqual(total, 5)
            self.assertEqual(
                [p.name for p in paths],
                ["chunk_0001.csv.gz", "chunk_0002.csv.gz", "chunk_0003.csv.gz"],
            )
            with gzip.open(paths[0], "rt", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), '"00","0"\n"01","1"\n')
            with gzip.open(paths[2], "rt", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), '"04","4"\n')

    def test_generator_can_stop_early_for_cancel(self):
        import tempfile

        def rows():
            yield ["a"]
            return

        with tempfile.TemporaryDirectory() as tmp:
            _paths, total = self.mod.write_gzip_csv_chunks(rows(), Path(tmp))
        self.assertEqual(total, 1)

    def test_copy_sql_shape(self):
        sql = self.mod.build_copy_sql(
            "DB.SCH.T",
            ["GEOM", "NAME", "PROPS"],
            ["ST_GEOGFROMWKB(TO_BINARY($1, 'HEX'))", "$2", "PARSE_JSON($3)"],
            "@~/qgis_export/abc/",
        )
        self.assertEqual(
            sql,
            "COPY INTO DB.SCH.T (GEOM, NAME, PROPS) FROM (SELECT "
            "ST_GEOGFROMWKB(TO_BINARY($1, 'HEX')), $2, PARSE_JSON($3) "
            "FROM @~/qgis_export/abc/) FILE_FORMAT = (TYPE = CSV "
            "COMPRESSION = GZIP FIELD_OPTIONALLY_ENCLOSED_BY = '\"' "
            "NULL_IF = ('\\\\N') EMPTY_FIELD_AS_NULL = FALSE "
            "ESCAPE_UNENCLOSED_FIELD = NONE) PURGE = TRUE",
        )

    def test_put_sql_shape_and_quote_escaping(self):
        sql = self.mod.build_put_sql(Path("/tmp/o'x"), "@~/qgis_export/abc/")
        self.assertEqual(
            sql,
            "PUT 'file:///tmp/o''x/chunk_*.csv.gz' @~/qgis_export/abc/ "
            "AUTO_COMPRESS=FALSE OVERWRITE=TRUE",
        )

    def test_rows_loaded_sums_per_file_results(self):
        result = [
            ("a.gz", "LOADED", 10, 10, 1, 0, None, None, None, None),
            ("b.gz", "LOADED", 5, 5, 1, 0, None, None, None, None),
        ]
        self.assertEqual(self.mod.rows_loaded(result), 15)
        self.assertEqual(
            self.mod.rows_loaded([("Copy executed with 0 files processed.",)]), 0
        )

    def _executor(self, fail_on=None, copy_rows=None):
        statements = []

        def execute(sql):
            statements.append(sql)
            if fail_on and sql.startswith(fail_on):
                raise RuntimeError("boom")

            class _Cur:
                def fetchall(self_):
                    return copy_rows if sql.startswith("COPY") else []

                def close(self_):
                    pass

            return _Cur()

        return execute, statements

    def test_stage_and_copy_runs_put_copy_remove(self):
        execute, statements = self._executor(
            copy_rows=[("a.gz", "LOADED", 3, 3, 1, 0)]
        )
        loaded = self.mod.stage_and_copy(
            execute, "T", ["GEOM"], ["$1"], Path("/tmp/x")
        )
        self.assertEqual(loaded, 3)
        self.assertEqual(
            [s.split(" ", 1)[0] for s in statements], ["PUT", "COPY", "REMOVE"]
        )
        stage = statements[0].split("' ")[1].split(" ")[0]
        self.assertTrue(stage.startswith("@~/qgis_export/"))
        self.assertIn(f"FROM {stage})", statements[1])
        self.assertEqual(statements[2], f"REMOVE {stage}")

    def test_put_failure_raises_stage_error_and_still_removes(self):
        execute, statements = self._executor(fail_on="PUT")
        with self.assertRaises(self.mod.StageUploadError):
            self.mod.stage_and_copy(execute, "T", ["GEOM"], ["$1"], Path("/tmp/x"))
        self.assertEqual(
            [s.split(" ", 1)[0] for s in statements], ["PUT", "REMOVE"]
        )

    def test_copy_failure_propagates_and_still_removes(self):
        execute, statements = self._executor(fail_on="COPY")
        with self.assertRaises(RuntimeError):
            self.mod.stage_and_copy(execute, "T", ["GEOM"], ["$1"], Path("/tmp/x"))
        self.assertEqual(statements[-1].split(" ", 1)[0], "REMOVE")

    def test_remove_failure_is_logged_not_raised(self):
        execute, _ = self._executor(fail_on="REMOVE", copy_rows=[])
        messages = []
        loaded = self.mod.stage_and_copy(
            execute, "T", ["GEOM"], ["$1"], Path("/tmp/x"), log=messages.append
        )
        self.assertEqual(loaded, 0)
        self.assertEqual(len(messages), 1)

    def test_algorithm_wires_stage_with_values_fallback(self):
        content = (ROOT / "qgis_snowflake_connector_algorithm.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("def _insert_via_stage(", content)
        self.assertIn("def _insert_via_values(", content)
        self.assertIn("except StageUploadError", content)
        self.assertIn("if rows_inserted is None:", content)
        self.assertIn('select_expressions.append(f"PARSE_JSON(${position})")', content)
        self.assertIn("ST_GEOGFROMWKB(TO_BINARY($1, 'HEX'))", content)
        # ST_SETSRID is not allowed inside COPY: use the 2-argument constructor.
        self.assertIn(
            "ST_GEOMETRYFROMWKB(TO_BINARY($1, 'HEX'), {int(source_srid)})", content
        )
        stage_body = content.split("def _insert_via_stage(")[1].split(
            "def _insert_via_values("
        )[0]
        self.assertNotIn("ST_SETSRID", stage_body)


def _extract_source(
    path: Path, *names: str, class_name: str = "", namespace: dict = None
) -> dict:
    """Exec selected top-level assignments/functions (or class methods) of a
    plugin module that cannot be imported without QGIS; return the namespace."""
    import ast
    import textwrap

    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    body = tree.body
    if class_name:
        body = next(
            node for node in body
            if isinstance(node, ast.ClassDef) and node.name == class_name
        ).body
    chunks = []
    for node in body:
        node_name = (
            node.name
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
            else next(
                (t.id for t in getattr(node, "targets", []) if hasattr(t, "id")), ""
            )
        )
        if node_name in names:
            chunks.append(ast.get_source_segment(source, node))
    namespace = dict(namespace or {})
    namespace.setdefault("typing", __import__("typing"))
    exec(textwrap.dedent("\n\n".join(chunks)), namespace)  # noqa: S102
    return namespace


class TestGeometryEditSql(unittest.TestCase):
    def test_geometry_value_expression_converts_text_without_cast(self):
        ns = _extract_source(
            ROOT / "helpers" / "data_base.py",
            "_GEO_CONVERTER",
            "_geometry_value_expression",
        )
        expr = ns["_geometry_value_expression"]
        self.assertEqual(expr("GEOGRAPHY"), "TO_GEOGRAPHY(TO_VARCHAR(v.g))")
        self.assertEqual(expr("GEOMETRY"), "TO_GEOMETRY(TO_VARCHAR(v.g))")
        self.assertEqual(expr("GEOMETRY", "3857"), "TO_GEOMETRY(TO_VARCHAR(v.g), 3857)")
        self.assertEqual(expr("GEOMETRY", 0), "TO_GEOMETRY(TO_VARCHAR(v.g))")
        self.assertEqual(expr("GEOGRAPHY", 4326), "TO_GEOGRAPHY(TO_VARCHAR(v.g))")
        self.assertEqual(expr(None), "v.g")
        content = (ROOT / "helpers" / "data_base.py").read_text(encoding="utf-8")
        self.assertNotIn("::GEOGRAPHY", content)
        self.assertIn("SET {geom} = {geom_value} ", content)


class TestUnwrapValue(unittest.TestCase):
    def test_qt_date_types_become_python_types(self):
        import datetime

        class QVariant:
            def __init__(self, value=None, null=False):
                self._value, self._null = value, null

            def isNull(self):
                return self._null

            def value(self):
                return self._value

        class _Temporal:
            def __init__(self, py, valid=True):
                self._py, self._valid = py, valid

            def isValid(self):
                return self._valid

        class QDate(_Temporal):
            def toPyDate(self):
                return self._py

        class QDateTime(_Temporal):
            def toPyDateTime(self):
                return self._py

        class QTime(_Temporal):
            def toPyTime(self):
                return self._py

        ns = _extract_source(
            ROOT / "providers" / "sf_vector_data_provider.py",
            "_unwrap_value",
            class_name="SFVectorDataProvider",
            namespace={
                "QVariant": QVariant, "QDate": QDate,
                "QDateTime": QDateTime, "QTime": QTime,
            },
        )
        unwrap = ns["_unwrap_value"]
        day = datetime.date(2024, 1, 2)
        stamp = datetime.datetime(2024, 1, 2, 3, 4, 5)
        at = datetime.time(3, 4, 5)
        self.assertEqual(unwrap(QDate(day)), day)
        self.assertEqual(unwrap(QDateTime(stamp)), stamp)
        self.assertEqual(unwrap(QTime(at)), at)
        self.assertEqual(unwrap(QVariant(QDate(day))), day)
        self.assertIsNone(unwrap(QVariant(null=True)))
        self.assertIsNone(unwrap(QDate(day, valid=False)))
        self.assertEqual(unwrap(7), 7)
        self.assertEqual(unwrap("x"), "x")


class TestStableFeatureIds(unittest.TestCase):
    def test_preload_decision(self):
        ns = _extract_source(
            ROOT / "providers" / "sf_feature_iterator.py",
            "_should_preload_feature_cache",
        )
        decide = ns["_should_preload_feature_cache"]
        base = dict(
            edit_capable=True,
            features_loaded=False,
            extent_mode=False,
            viewport_candidate=False,
            identity_transform=True,
            is_filtered_request=True,
        )
        self.assertTrue(decide(**base))
        for key, value in (
            ("edit_capable", False),
            ("features_loaded", True),
            ("extent_mode", True),
            ("viewport_candidate", True),
            ("identity_transform", False),
            ("is_filtered_request", False),
        ):
            self.assertFalse(decide(**{**base, key: value}), key)

    def test_iterator_preloads_cache_before_filtered_requests(self):
        content = (ROOT / "providers" / "sf_feature_iterator.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("_should_preload_feature_cache(", content)
        preload = content.index("is_filtered_request = (")
        sql_branch = content.index("geom_column = self._provider.get_geometry_column()")
        self.assertLess(preload, sql_branch)

    def test_inserted_features_get_cache_positions_not_pk_values(self):
        class Feat:
            def __init__(self, fid, pk):
                self._id, self._pk = fid, pk

            def id(self):
                return self._id

            def setId(self, fid):
                self._id = fid

            def attribute(self, name):
                return self._pk

        class Log:
            @staticmethod
            def logMessage(*args):
                raise AssertionError(args)

        ns = _extract_source(
            ROOT / "providers" / "sf_vector_data_provider.py",
            "_stamp_inserted_feature_ids",
            class_name="SFVectorDataProvider",
            namespace={"QgsFeature": Feat, "QgsMessageLog": Log, "Qgis": object},
        )

        class Provider:
            _primary_key = "ID"
            _stamp = ns["_stamp_inserted_feature_ids"]

            def __init__(self):
                # primary keys 100/200/300 sit at positions 0/1/2
                self._features = [Feat(0, 100), Feat(1, 200), Feat(2, 300)]

            def _ensure_features_loaded(self):
                pass

            @staticmethod
            def _unwrap_value(val):
                return val

        inserted = [Feat(-1, 300), Feat(-2, 999), Feat(-3, None)]
        Provider()._stamp(inserted)
        self.assertEqual([f.id() for f in inserted], [2, -2, -3])
        content = (ROOT / "providers" / "sf_vector_data_provider.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("feat.setId(int(pk_val))", content)


class TestH3Export(unittest.TestCase):
    def _h3(self):
        import importlib

        _install_stubs(self)
        return importlib.import_module("sfx.helpers.h3_export")

    def test_cell_text_and_expressions(self):
        h3 = self._h3()
        self.assertTrue(h3.is_h3_column_type("number"))
        self.assertTrue(h3.is_h3_column_type("TEXT"))
        self.assertFalse(h3.is_h3_column_type("GEOGRAPHY"))
        self.assertFalse(h3.is_h3_column_type(None))
        self.assertIsNone(h3.h3_cell_text(None))
        self.assertEqual(h3.h3_cell_text(612846778513358847), "612846778513358847")
        self.assertEqual(h3.h3_cell_text(6.0e17), "600000000000000000")
        self.assertEqual(h3.h3_cell_text("872830828ffffff"), "872830828ffffff")
        self.assertEqual(h3.h3_copy_expression("NUMBER"), "TO_NUMBER($1)")
        self.assertEqual(h3.h3_copy_expression("TEXT"), "$1")

    def test_values_literals(self):
        h3 = self._h3()
        self.assertEqual(
            h3.h3_values_literal("NUMBER", 612846778513358847), "612846778513358847"
        )
        self.assertEqual(h3.h3_values_literal("NUMBER", None), "NULL")
        self.assertEqual(h3.h3_values_literal("NUMBER", "abc"), "NULL")
        self.assertEqual(
            h3.h3_values_literal("TEXT", "872830828ffffff"), "'872830828ffffff'"
        )
        self.assertEqual(h3.h3_values_literal("TEXT", "a'b"), "'a''b'")

    def _algorithm_methods(self):
        import importlib

        _install_stubs(self)
        sql_helpers = importlib.import_module("sfx.helpers.sql")

        class QMetaType:
            class Type:
                QString = "string"
                Int = "int"
                Double = "double"

        return _extract_source(
            ROOT / "qgis_snowflake_connector_algorithm.py",
            "get_create_table_query",
            "_export_attribute_fields",
            "get_field_type_from_code_type",
            class_name="QGISSnowflakeConnectorAlgorithm",
            namespace={
                "QMetaType": QMetaType,
                "quote_identifier": sql_helpers.quote_identifier,
                "qualified_table_name": sql_helpers.qualified_table_name,
            },
        )

    def _source(self):
        class Field:
            def __init__(self, name, kind):
                self._name, self._kind = name, kind

            def name(self):
                return self._name

            def type(self):
                return self._kind

            def subType(self):
                return self._kind

        class Source:
            def fields(self_):
                return [Field("H3_INDEX", "string"), Field("NAME", "string"),
                        Field("CNT", "int")]

        return Source()

    def _algorithm(self):
        ns = self._algorithm_methods()

        class Algorithm:
            get_create_table_query = ns["get_create_table_query"]
            get_field_type_from_code_type = ns["get_field_type_from_code_type"]
            _export_attribute_fields = staticmethod(ns["_export_attribute_fields"])

        return Algorithm()

    def test_create_table_uses_h3_column_type_and_skips_cell_field(self):
        alg = self._algorithm()
        for h3_type in ("NUMBER", "TEXT"):
            query = alg.get_create_table_query(
                geom_column="CELL", source=self._source(), is_snowflake_layer=False,
                database_name="DB", schema_name="S", table_name="T",
                h3_column_type=h3_type, h3_source_field="H3_INDEX",
            )
            self.assertIn(f"(CELL {h3_type},", query)
            self.assertNotIn("H3_INDEX", query)
            self.assertNotIn("GEOGRAPHY", query)
            self.assertIn("NAME TEXT", query)

    def test_create_table_default_is_still_geography(self):
        query = self._algorithm().get_create_table_query(
            geom_column="GEOM", source=self._source(), is_snowflake_layer=False,
            database_name="DB", schema_name="S", table_name="T",
        )
        self.assertIn("(GEOM GEOGRAPHY,", query)
        self.assertIn("H3_INDEX TEXT", query)

    def test_algorithm_wires_h3_export_through_both_loaders(self):
        content = (ROOT / "qgis_snowflake_connector_algorithm.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("def _h3_source(", content)
        self.assertEqual(content.count("h3_source=h3_source,"), 2)
        self.assertIn("geom_expr = h3_copy_expression(h3_source[0])", content)
        self.assertIn("h3_values_literal(h3_source[0], cell)", content)
        self.assertIn("h3_cell_text(cell)", content)


if __name__ == "__main__":
    unittest.main()
