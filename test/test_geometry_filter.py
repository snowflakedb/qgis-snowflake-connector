"""Unit tests for helpers/geometry_filter.py and spatial-filter dialog wiring.

CI runs these without a QGIS runtime. Pure helpers are imported directly;
collect / simplify paths use lightweight duck-typed geometry stubs.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types
import unittest
import warnings


ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_geometry_filter_with_qgis_stubs(testcase):
    """Load geometry_filter against a self-contained qgis.core stub."""
    names = (
        "qgis",
        "qgis.core",
    )
    saved = {n: sys.modules.get(n) for n in names}

    def _restore():
        for n, prev in saved.items():
            if prev is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = prev
        sys.modules.pop("helpers.geometry_filter", None)

    testcase.addCleanup(_restore)

    class _FakeCsException(Exception):
        pass

    class _FakeRect:
        def __init__(self, xmin, ymin, xmax, ymax):
            self._b = (xmin, ymin, xmax, ymax)

        def xMinimum(self):
            return self._b[0]

        def yMinimum(self):
            return self._b[1]

        def xMaximum(self):
            return self._b[2]

        def yMaximum(self):
            return self._b[3]

    class _FakeGeometry:
        def __init__(self, wkt="POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))", empty=False, valid=True):
            self._wkt = wkt
            self._empty = empty
            self._valid = valid
            self._bbox = _FakeRect(0, 0, 1, 1)

        def isEmpty(self):
            return self._empty

        def isGeosValid(self):
            return self._valid

        def makeValid(self):
            return _FakeGeometry(self._wkt, empty=self._empty, valid=True)

        def asWkt(self, precision=None):
            return self._wkt

        def simplify(self, tol):
            # Shrink synthetic WKT so simplify_to_fit can succeed in tests.
            if "LARGE" in self._wkt:
                return _FakeGeometry("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
            return _FakeGeometry(self._wkt)

        def transform(self, _xform):
            return 0

        def boundingBox(self):
            return self._bbox

        def wkbType(self):
            return 3

        def __copy__(self):
            return _FakeGeometry(self._wkt, self._empty, self._valid)

    class _FakeCrs:
        def __init__(self, auth="EPSG:4326", valid=True):
            self._auth = auth
            self._valid = valid

        def isValid(self):
            return self._valid

        def __eq__(self, other):
            return isinstance(other, _FakeCrs) and self._auth == other._auth

        @staticmethod
        def fromEpsgId(epsg):
            return _FakeCrs(f"EPSG:{epsg}", valid=bool(epsg))

    class _FakeTransform:
        def __init__(self, *args, **kwargs):
            pass

    class _FakeProject:
        @staticmethod
        def instance():
            return object()

    class _FakeWkbTypes:
        class GeometryType:
            NullGeometry = 4
            PointGeometry = 0
            LineGeometry = 1
            PolygonGeometry = 2

        @staticmethod
        def displayString(_t):
            return "Polygon"

    class _FakeFeature:
        def __init__(self, geom):
            self._geom = geom

        def geometry(self):
            return self._geom

    class _FakeVectorLayer:
        def __init__(
            self,
            geoms=None,
            selected=None,
            valid=True,
            geom_type=None,
            crs=None,
            name="layer",
        ):
            self._geoms = list(geoms or [])
            self._selected = list(selected) if selected is not None else list(self._geoms)
            self._valid = valid
            self._geom_type = (
                geom_type
                if geom_type is not None
                else _FakeWkbTypes.GeometryType.PolygonGeometry
            )
            self._crs = crs if crs is not None else _FakeCrs()
            self._name = name

        def isValid(self):
            return self._valid

        def geometryType(self):
            return self._geom_type

        def selectedFeatureCount(self):
            return len(self._selected)

        def featureCount(self):
            return len(self._geoms)

        def name(self):
            return self._name

        def crs(self):
            return self._crs

        def getFeatures(self):
            return (_FakeFeature(g) for g in self._geoms)

        def getSelectedFeatures(self):
            return (_FakeFeature(g) for g in self._selected)

    # Patch QgsGeometry constructor used as QgsGeometry(geom) copy.
    def _geom_factory(other=None):
        if other is None:
            return _FakeGeometry(empty=True)
        if isinstance(other, _FakeGeometry):
            copied = _FakeGeometry(other._wkt, other._empty, other._valid)
            copied._bbox = other._bbox
            return copied
        return _FakeGeometry()

    _geom_factory.unaryUnion = staticmethod(
        lambda geoms: geoms[0] if geoms else _FakeGeometry(empty=True)
    )
    _geom_factory.collectGeometry = staticmethod(
        lambda geoms: geoms[0] if geoms else _FakeGeometry(empty=True)
    )

    qgis = types.ModuleType("qgis")
    core = types.ModuleType("qgis.core")
    core.QgsCoordinateReferenceSystem = _FakeCrs
    core.QgsCoordinateTransform = _FakeTransform
    core.QgsCsException = _FakeCsException
    core.QgsGeometry = _geom_factory
    core.QgsProject = _FakeProject
    core.QgsVectorLayer = _FakeVectorLayer
    core.QgsWkbTypes = _FakeWkbTypes
    qgis.core = core
    sys.modules["qgis"] = qgis
    sys.modules["qgis.core"] = core

    # Ensure helpers.sql is importable as a package sibling.
    if "helpers" not in sys.modules:
        helpers_pkg = types.ModuleType("helpers")
        helpers_pkg.__path__ = [str(ROOT / "helpers")]
        sys.modules["helpers"] = helpers_pkg

    if "helpers.sql" not in sys.modules:
        sql_spec = importlib.util.spec_from_file_location(
            "helpers.sql", ROOT / "helpers" / "sql.py"
        )
        sql_mod = importlib.util.module_from_spec(sql_spec)
        sys.modules["helpers.sql"] = sql_mod
        sql_spec.loader.exec_module(sql_mod)

    spec = importlib.util.spec_from_file_location(
        "helpers.geometry_filter",
        ROOT / "helpers" / "geometry_filter.py",
        submodule_search_locations=[str(ROOT / "helpers")],
    )
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "helpers"
    sys.modules["helpers.geometry_filter"] = mod
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="__package__ != __spec__.parent",
            category=ImportWarning,
        )
        spec.loader.exec_module(mod)
    mod._FakeGeometry = _FakeGeometry
    mod._FakeVectorLayer = _FakeVectorLayer
    mod._FakeCrs = _FakeCrs
    mod._FakeWkbTypes = _FakeWkbTypes

    _orig_format = mod.format_wkt_sql_literal

    def _format_quiet(*args, **kwargs):
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="__package__ != __spec__.parent",
                category=ImportWarning,
            )
            return _orig_format(*args, **kwargs)

    mod.format_wkt_sql_literal = _format_quiet
    return mod


class TestPureGeometryFilterHelpers(unittest.TestCase):
    def setUp(self):
        self.mod = _load_geometry_filter_with_qgis_stubs(self)

    def test_is_valid_lonlat_extent(self):
        self.assertTrue(self.mod.is_valid_lonlat_extent(-10, -10, 10, 10))
        self.assertFalse(self.mod.is_valid_lonlat_extent(-200, -10, 10, 10))
        self.assertFalse(self.mod.is_valid_lonlat_extent(-10, -100, 10, 10))

    def test_elide_wkt_short_unchanged(self):
        wkt = "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))"
        self.assertEqual(self.mod.elide_wkt_for_preview(wkt), wkt)

    def test_elide_wkt_long(self):
        wkt = "MULTIPOLYGON(" + ("(0 0, 1 0, 1 1, 0 1, 0 0)," * 20) + ")"
        elided = self.mod.elide_wkt_for_preview(wkt, max_show=40)
        self.assertTrue(elided.startswith("MULTIPOLYGON"))
        self.assertIn("…", elided)
        self.assertLess(len(elided), len(wkt))

    def test_format_wkt_sql_literal_quotes(self):
        lit = self.mod.format_wkt_sql_literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        self.assertTrue(lit.startswith("'"))
        self.assertTrue(lit.endswith("'"))
        self.assertNotIn("/*", lit)

    def test_format_wkt_sql_literal_escapes_quote(self):
        lit = self.mod.format_wkt_sql_literal("TEXT('O''Brien')")
        # quote_literal doubles single quotes after escaping backslashes.
        self.assertIn("''", lit)

    def test_format_wkt_sql_literal_preview_elides(self):
        wkt = "MULTIPOLYGON(" + ("(0 0, 1 0, 1 1, 0 1, 0 0)," * 30) + ")"
        lit = self.mod.format_wkt_sql_literal(wkt, preview=True, max_show=40)
        self.assertIn("/*", lit)
        self.assertIn("*/", lit)
        self.assertIn("…", lit)
        # Comment must be outside the quoted literal.
        self.assertRegex(lit, r"'MULTIPOLYGON\(\(…\)\)' /\*")


class TestSimplifyToFit(unittest.TestCase):
    def setUp(self):
        self.mod = _load_geometry_filter_with_qgis_stubs(self)

    def test_already_fits(self):
        geom = self.mod._FakeGeometry("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        out, tol, wkt = self.mod.simplify_to_fit(geom, max_wkt_chars=10_000)
        self.assertIsNone(tol)
        self.assertEqual(wkt, geom.asWkt())

    def test_simplify_reduces_large_wkt(self):
        large = self.mod._FakeGeometry("POLYGON((LARGE " + ("0 0," * 5000) + "0 0))")
        self.assertGreater(len(large.asWkt()), 100)
        out, tol, wkt = self.mod.simplify_to_fit(large, max_wkt_chars=100)
        self.assertIsNotNone(tol)
        self.assertLessEqual(len(wkt), 100)

    def test_simplify_still_too_large_raises(self):
        FakeGeometry = self.mod._FakeGeometry

        class Stubborn(FakeGeometry):
            def simplify(self, tol):
                return FakeGeometry(self._wkt)

        stubborn = Stubborn("X" * 500)
        with self.assertRaises(self.mod.GeometryFilterTooLargeError) as ctx:
            self.mod.simplify_to_fit(stubborn, max_wkt_chars=50, tolerances=(0.1, 1.0))
        self.assertGreaterEqual(ctx.exception.wkt_chars, 50)


class TestCollectFilterGeometry(unittest.TestCase):
    def setUp(self):
        self.mod = _load_geometry_filter_with_qgis_stubs(self)

    def test_single_polygon(self):
        layer = self.mod._FakeVectorLayer(
            geoms=[self.mod._FakeGeometry("POLYGON((0 0, 2 0, 2 2, 0 2, 0 0))")]
        )
        wkt, info = self.mod.collect_filter_geometry(
            layer, selected_only=False, target_crs=4326
        )
        self.assertIn("POLYGON", wkt)
        self.assertEqual(info.feature_count, 1)
        self.assertFalse(info.simplified)

    def test_selected_features_only(self):
        g1 = self.mod._FakeGeometry("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        g2 = self.mod._FakeGeometry("POLYGON((5 5, 6 5, 6 6, 5 6, 5 5))")
        layer = self.mod._FakeVectorLayer(geoms=[g1, g2], selected=[g2])
        wkt, info = self.mod.collect_filter_geometry(
            layer, selected_only=True, target_crs="EPSG:4326"
        )
        self.assertEqual(info.feature_count, 1)
        self.assertIn("5 5", wkt)

    def test_empty_selection_raises(self):
        layer = self.mod._FakeVectorLayer(
            geoms=[self.mod._FakeGeometry()], selected=[]
        )
        with self.assertRaises(self.mod.GeometryFilterError) as ctx:
            self.mod.collect_filter_geometry(
                layer, selected_only=True, target_crs=4326
            )
        self.assertIn("No features are selected", str(ctx.exception))

    def test_empty_layer_raises(self):
        layer = self.mod._FakeVectorLayer(geoms=[])
        with self.assertRaises(self.mod.GeometryFilterError) as ctx:
            self.mod.collect_filter_geometry(
                layer, selected_only=False, target_crs=4326
            )
        self.assertIn("no usable", str(ctx.exception).lower())

    def test_null_geometry_layer_raises(self):
        layer = self.mod._FakeVectorLayer(
            geoms=[],
            geom_type=self.mod._FakeWkbTypes.GeometryType.NullGeometry,
        )
        with self.assertRaises(self.mod.GeometryFilterError) as ctx:
            self.mod.collect_filter_geometry(
                layer, selected_only=False, target_crs=4326
            )
        self.assertIn("no geometry column", str(ctx.exception).lower())

    def test_invalid_layer_raises(self):
        layer = self.mod._FakeVectorLayer(valid=False)
        with self.assertRaises(self.mod.GeometryFilterError):
            self.mod.collect_filter_geometry(
                layer, selected_only=False, target_crs=4326
            )

    def test_too_many_features_raises(self):
        geoms = [self.mod._FakeGeometry() for _ in range(5)]
        layer = self.mod._FakeVectorLayer(geoms=geoms)
        with self.assertRaises(self.mod.GeometryFilterError) as ctx:
            self.mod.collect_filter_geometry(
                layer, selected_only=False, target_crs=4326, max_features=3
            )
        self.assertIn("Too many features", str(ctx.exception))

    def test_oversized_without_simplify_raises(self):
        large = self.mod._FakeGeometry("POLYGON((LARGE " + ("0 0," * 2000) + "0 0))")
        layer = self.mod._FakeVectorLayer(geoms=[large])
        with self.assertRaises(self.mod.GeometryFilterTooLargeError):
            self.mod.collect_filter_geometry(
                layer,
                selected_only=False,
                target_crs=4326,
                max_wkt_chars=100,
                allow_simplify=False,
            )

    def test_oversized_with_simplify_succeeds(self):
        large = self.mod._FakeGeometry("POLYGON((LARGE " + ("0 0," * 2000) + "0 0))")
        layer = self.mod._FakeVectorLayer(geoms=[large])
        wkt, info = self.mod.collect_filter_geometry(
            layer,
            selected_only=False,
            target_crs=4326,
            max_wkt_chars=100,
            allow_simplify=True,
        )
        self.assertTrue(info.simplified)
        self.assertLessEqual(len(wkt), 100)

    def test_require_lonlat_rejects_out_of_range(self):
        class BadBBox:
            def xMinimum(self):
                return -200.0

            def yMinimum(self):
                return -10.0

            def xMaximum(self):
                return 10.0

            def yMaximum(self):
                return 10.0

        geom = self.mod._FakeGeometry()
        geom._bbox = BadBBox()
        layer = self.mod._FakeVectorLayer(geoms=[geom])
        with self.assertRaises(self.mod.GeometryFilterError) as ctx:
            self.mod.collect_filter_geometry(
                layer,
                selected_only=False,
                target_crs=4326,
                require_lonlat=True,
            )
        self.assertIn("WGS84", str(ctx.exception))

    def test_multi_feature_union(self):
        g1 = self.mod._FakeGeometry("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        g2 = self.mod._FakeGeometry("POLYGON((1 0, 2 0, 2 1, 1 1, 1 0))")
        layer = self.mod._FakeVectorLayer(geoms=[g1, g2])
        wkt, info = self.mod.collect_filter_geometry(
            layer, selected_only=False, target_crs=4326
        )
        self.assertEqual(info.feature_count, 2)
        self.assertTrue(wkt)


class TestSpatialFilterDialogSource(unittest.TestCase):
    """Source-inspection coverage for dialog geometry-filter wiring."""

    def _read(self):
        return (ROOT / "dialogs" / "sf_spatial_filter_dialog.py").read_text()

    def test_dialog_has_geometry_source_radios(self):
        source = self._read()
        self.assertIn("Use layer geometry", source)
        self.assertIn("Use geometry of selected features", source)
        self.assertIn("Bounding box (extent)", source)
        self.assertIn("QgsMapLayerComboBox", source)

    def test_dialog_keeps_extent_controls(self):
        source = self._read()
        self.assertIn("Use current map extent", source)
        self.assertIn("Use layer extent", source)
        self.assertIn("Draw extent on map", source)

    def test_dialog_uses_geometry_filter_helper(self):
        source = self._read()
        self.assertIn("collect_filter_geometry", source)
        self.assertIn("GeometryFilterTooLargeError", source)
        self.assertIn("format_wkt_sql_literal", source)
        self.assertIn("Simplify filter geometry?", source)

    def test_build_sql_supports_preview_flag(self):
        source = self._read()
        self.assertIn("def build_sql(self, preview: bool = False)", source)
        self.assertIn("preview=preview", source)
        self.assertIn("build_sql(preview=False)", source)

    def test_geometry_target_crs_for_geometry_columns(self):
        source = self._read()
        self.assertIn("def _target_crs(self)", source)
        self.assertIn('geo_column_type == "GEOMETRY"', source)
        self.assertIn("resolve_srid_crs(self.connection_name, self.srid)", source)

    def test_extent_transforms_to_target_crs(self):
        source = self._read()
        self.assertIn("def _transform_extent_to_target_crs", source)
        self.assertNotIn("_transform_extent_to_wgs84", source)
        self.assertIn("self._target_crs()", source)
        self.assertIn("_update_extent_labels", source)
        self.assertIn("xmin_label", source)

    def test_dialog_has_predicate_picker(self):
        source = self._read()
        self.assertIn("predicate_combo", source)
        self.assertIn("distance_spin", source)
        self.assertIn("build_spatial_predicate", source)
        self.assertIn("ST_DWITHIN requires a Distance", source)

    def test_validate_requires_geometry_when_selected(self):
        source = self._read()
        self.assertIn("No filter geometry", source)
        self.assertIn("_uses_geometry_source", source)


class TestSpatialPredicateHelper(unittest.TestCase):
    """Unit tests for helpers.spatial_predicate.build_spatial_predicate."""

    @classmethod
    def setUpClass(cls):
        import importlib.util

        path = ROOT / "helpers" / "spatial_predicate.py"
        spec = importlib.util.spec_from_file_location(
            "spatial_predicate_under_test", path
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.mod = mod

    def _literal(self, wkt, preview=False):
        gf = _load_geometry_filter_with_qgis_stubs(self)
        return gf.format_wkt_sql_literal(wkt, preview=preview)

    def test_geography_intersects(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        sql = self.mod.build_spatial_predicate(
            "GEOM", lit, "GEOGRAPHY", 4326, predicate="ST_INTERSECTS"
        )
        self.assertEqual(sql, f"ST_INTERSECTS(GEOM, TO_GEOGRAPHY({lit}))")

    def test_geometry_contains_with_srid(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        sql = self.mod.build_spatial_predicate(
            "GEOM", lit, "GEOMETRY", 3857, predicate="ST_CONTAINS"
        )
        self.assertEqual(
            sql, f"ST_CONTAINS(GEOM, ST_GEOMETRYFROMWKT({lit}, 3857))"
        )

    def test_geometry_within_without_srid(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        sql = self.mod.build_spatial_predicate(
            "GEOM", lit, "GEOMETRY", 0, predicate="ST_WITHIN"
        )
        self.assertEqual(sql, f"ST_WITHIN(GEOM, ST_GEOMETRYFROMWKT({lit}))")

    def test_h3_intersects(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        sql = self.mod.build_spatial_predicate(
            "GEOM", lit, "NUMBER", 4326, predicate="ST_INTERSECTS"
        )
        self.assertEqual(
            sql,
            f"ST_INTERSECTS(H3_CELL_TO_BOUNDARY(GEOM), TO_GEOGRAPHY({lit}))",
        )

    def test_dwithin_geography(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        sql = self.mod.build_spatial_predicate(
            "GEOM",
            lit,
            "GEOGRAPHY",
            4326,
            predicate="ST_DWITHIN",
            distance=100.5,
        )
        self.assertEqual(
            sql, f"ST_DWITHIN(GEOM, TO_GEOGRAPHY({lit}), 100.5)"
        )

    def test_dwithin_geometry_uses_st_distance(self):
        # Snowflake's ST_DWITHIN only accepts GEOGRAPHY; GEOMETRY needs ST_DISTANCE.
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        sql = self.mod.build_spatial_predicate(
            "GEOM", lit, "GEOMETRY", 0, predicate="ST_DWITHIN", distance=50
        )
        self.assertEqual(
            sql, f"ST_DISTANCE(GEOM, ST_GEOMETRYFROMWKT({lit})) <= 50.0"
        )
        self.assertNotIn("ST_DWITHIN", sql)

    def test_dwithin_requires_positive_distance(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        for bad in (None, 0, -1, "x"):
            with self.assertRaises(ValueError):
                self.mod.build_spatial_predicate(
                    "GEOM",
                    lit,
                    "GEOGRAPHY",
                    4326,
                    predicate="ST_DWITHIN",
                    distance=bad,
                )

    def test_unknown_predicate_raises(self):
        lit = self._literal("POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        with self.assertRaises(ValueError):
            self.mod.build_spatial_predicate(
                "GEOM", lit, "GEOGRAPHY", 4326, predicate="ST_OVERLAPS"
            )

    def test_bbox_geometry_srid_ends_with_srid(self):
        """P0: GEOMETRY bbox WKT is wrapped with the column SRID."""
        lit = self._literal(
            "POLYGON((0.0 0.0, 1000.0 0.0, 1000.0 1000.0, 0.0 1000.0, 0.0 0.0))"
        )
        sql = self.mod.build_spatial_predicate(
            "GEOM", lit, "GEOMETRY", 3857, predicate="ST_INTERSECTS"
        )
        self.assertIn(", 3857)", sql)
        self.assertIn("ST_GEOMETRYFROMWKT(", sql)
        self.assertTrue(sql.startswith("ST_INTERSECTS("))


class TestSpatialPredicateSqlShapes(unittest.TestCase):
    """Verify predicate SQL shapes via the shared helper."""

    def setUp(self):
        self.mod = _load_geometry_filter_with_qgis_stubs(self)
        import importlib.util

        path = ROOT / "helpers" / "spatial_predicate.py"
        spec = importlib.util.spec_from_file_location(
            "spatial_predicate_shapes", path
        )
        self.pred = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pred)

    def _predicate(self, geo_column_type, srid, wkt, preview=False):
        literal = self.mod.format_wkt_sql_literal(wkt, preview=preview)
        return self.pred.build_spatial_predicate(
            "GEOM",
            literal,
            geo_column_type,
            srid,
            predicate="ST_INTERSECTS",
        )

    def test_geography_predicate(self):
        sql = self._predicate("GEOGRAPHY", 4326, "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        self.assertIn("TO_GEOGRAPHY(", sql)
        self.assertIn("ST_INTERSECTS(GEOM", sql)
        self.assertNotIn("H3_CELL", sql)

    def test_geometry_predicate_with_srid(self):
        sql = self._predicate("GEOMETRY", 3857, "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        self.assertIn("ST_GEOMETRYFROMWKT(", sql)
        self.assertIn(", 3857)", sql)

    def test_h3_predicate(self):
        sql = self._predicate("NUMBER", 4326, "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))")
        self.assertIn("H3_CELL_TO_BOUNDARY(GEOM)", sql)
        self.assertIn("TO_GEOGRAPHY(", sql)

    def test_preview_elides_large_wkt_in_predicate(self):
        wkt = "MULTIPOLYGON(" + ("(0 0, 1 0, 1 1, 0 1, 0 0)," * 40) + ")"
        preview = self._predicate("GEOGRAPHY", 4326, wkt, preview=True)
        real = self._predicate("GEOGRAPHY", 4326, wkt, preview=False)
        self.assertIn("/*", preview)
        self.assertNotIn("/*", real)
        self.assertLess(len(preview), len(real))
        self.assertIn(wkt[:20], real)


if __name__ == "__main__":
    unittest.main()
