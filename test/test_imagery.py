"""Tests for mine-maps imagery underlay (batch 3).

Pure tests run without QGIS. QGIS-gated tests create a small GeoTIFF when
PyQGIS and GDAL are available.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_grid.imagery import catalog as cat  # noqa: E402

try:
    from qgis.core import QgsApplication

    _HAS_QGIS = True
except Exception:  # pragma: no cover
    _HAS_QGIS = False


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestCatalog(unittest.TestCase):
    def test_roundtrip(self):
        item = cat.normalize_item(
            {
                "site": "Morenci",
                "acquisition_date": "2026-01-15",
                "kind": cat.KIND_FILE,
                "location": "/data/morenci.tif",
                "srid": 0,
                "title": "Jan",
            },
            connection_name="prod",
        )
        raw = cat.serialize_catalog([item])
        back = cat.parse_catalog(raw, connection_name="prod")
        self.assertEqual(len(back), 1)
        self.assertEqual(back[0].site, "Morenci")
        self.assertEqual(back[0].connection_name, "prod")
        self.assertEqual(back[0].srid, 0)

    def test_validation(self):
        self.assertIn("site", cat.validate_item({"kind": "file", "location": "/x", "acquisition_date": "2026-01-01"}))
        self.assertIn(
            "catalog_table",
            cat.validate_item(
                {
                    "kind": "stage",
                    "site": "S",
                    "location": "a.tif",
                    "acquisition_date": "2026-01-01",
                }
            ),
        )
        self.assertIsNone(
            cat.validate_item(
                {
                    "kind": "arcgis",
                    "site": "S",
                    "location": "https://example/ImageServer",
                    "acquisition_date": "2026-01-01",
                }
            )
        )

    def test_temporal_range(self):
        self.assertEqual(cat.temporal_range("2026-01-15"), ("2026-01-15", "2026-01-16"))
        self.assertEqual(
            cat.temporal_range("2026-01-15", "2026-03-01"), ("2026-01-15", "2026-03-01")
        )
        with self.assertRaises(ValueError):
            cat.temporal_range("2026-01-15", "2026-01-01")

    def test_stable_uri_roundtrip(self):
        uri = cat.stable_uri("my conn", "abc/def")
        self.assertTrue(uri.startswith("snowflake-imagery://"))
        self.assertEqual(cat.parse_stable_uri(uri), ("my conn", "abc/def"))
        self.assertIsNone(cat.parse_stable_uri("/tmp/x.tif"))

    def test_file_and_overview_hint(self):
        self.assertEqual(
            cat.file_source_path("https://example.com/a.tif"),
            "/vsicurl/https://example.com/a.tif",
        )
        self.assertIn("overviews", cat.looks_like_cog_or_has_overviews_hint("/a/site.tif"))
        self.assertEqual(cat.looks_like_cog_or_has_overviews_hint("/a/site.cog.tif"), "")

    def test_arcgis_source(self):
        uri, provider = cat.arcgis_layer_source("https://ex/ImageServer")
        self.assertEqual(provider, "arcgismapserver")
        self.assertTrue(uri.startswith("url="))
        uri, provider = cat.arcgis_layer_source("https://ex/wmts", "wmts")
        self.assertEqual(provider, "wms")


class TestImageryWiring(unittest.TestCase):
    def test_browser_and_dialog_wired(self):
        data_item = _read("entities/sf_data_item.py")
        self.assertIn('item_type == "imagery"', data_item)
        self.assertIn("on_add_imagery_triggered", data_item)
        self.assertIn("SFImageryDialog", data_item)
        dialog = _read("dialogs/sf_imagery_dialog.py")
        self.assertIn("KIND_STAGE", dialog)
        self.assertIn("Add site imagery", dialog)

    def test_path_handlers_and_temporal(self):
        resolver = _read("local_grid/imagery/path_resolver.py")
        self.assertIn("setPathWriter", resolver)
        self.assertIn("GET_PRESIGNED_URL", resolver)
        temporal = _read("sf_temporal_support.py")
        self.assertIn("apply_raster_temporal_range", temporal)
        plugin = _read("qgis_snowflake_connector.py")
        self.assertIn("register_path_handlers", plugin)

    def test_stage_setup_doc_exists(self):
        self.assertTrue((ROOT / "doc" / "imagery-stage-setup.sql").exists())


def _load_plugin_package():
    name = "sf_plugin_imagery_test"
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
class TestImageryWithQgis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QgsApplication([], False)
        cls.app.initQgis()
        cls.pkg = _load_plugin_package()

    @classmethod
    def tearDownClass(cls):
        cls.app.exitQgis()

    def test_path_writer_preprocessor_roundtrip(self):
        from local_grid.imagery.catalog import (
            KIND_FILE,
            file_source_path,
            normalize_item,
            parse_stable_uri,
            stable_uri,
        )

        resolver = importlib.import_module(f"{self.pkg}.local_grid.imagery.path_resolver")
        item = normalize_item(
            {
                "id": "roundtrip1",
                "site": "S",
                "acquisition_date": "2026-01-15",
                "kind": KIND_FILE,
                "location": "/tmp/mine_maps_roundtrip.tif",
                "srid": 0,
            },
            connection_name="testconn",
        )
        # Inject into settings module's find path via monkeypatch of _iter
        resolver._URL_CACHE.clear()
        original = resolver._iter_catalog_items

        def _fake():
            yield item

        resolver._iter_catalog_items = _fake
        try:
            path = file_source_path(item.location)
            written = resolver.path_writer(path)
            self.assertEqual(written, stable_uri("testconn", "roundtrip1"))
            # preprocessor needs find_item — stub settings.find_item
            settings = importlib.import_module(f"{self.pkg}.local_grid.imagery.settings")
            settings_mod = importlib.import_module("local_grid.imagery.settings")
            # Use catalog find via path_resolver.find_item
            orig_find = resolver.find_item
            resolver.find_item = lambda c, i: item if i == "roundtrip1" else None
            try:
                expanded = resolver.path_preprocessor(written)
                self.assertEqual(expanded, path)
            finally:
                resolver.find_item = orig_find
            self.assertEqual(parse_stable_uri(written), ("testconn", "roundtrip1"))
        finally:
            resolver._iter_catalog_items = original

    def test_geotiff_layer_with_temporal_and_crs(self):
        from osgeo import gdal, osr

        from qgis.core import QgsProject
        from qgis.PyQt.QtCore import QDateTime, Qt

        add_layer = importlib.import_module(f"{self.pkg}.local_grid.imagery.add_layer")
        catalog = importlib.import_module(f"{self.pkg}.local_grid.imagery.catalog")
        temporal = importlib.import_module(f"{self.pkg}.sf_temporal_support")

        with tempfile.TemporaryDirectory() as tmp:
            path = str(pathlib.Path(tmp) / "site.tif")
            driver = gdal.GetDriverByName("GTiff")
            ds = driver.Create(path, 4, 4, 1, gdal.GDT_Byte)
            ds.SetGeoTransform([1000, 10, 0, 2000, 0, -10])
            srs = osr.SpatialReference()
            srs.ImportFromWkt(
                'ENGCRS["Mine",EDATUM["Engineering datum"],'
                'CS[Cartesian,2],AXIS["X",east],AXIS["Y",north],'
                'UNIT["foot",0.3048]]'
            )
            ds.SetProjection(srs.ExportToWkt())
            band = ds.GetRasterBand(1)
            band.Fill(42)
            ds = None

            item = catalog.normalize_item(
                {
                    "id": "geotiff1",
                    "site": "Test",
                    "acquisition_date": "2026-02-01",
                    "kind": catalog.KIND_FILE,
                    "location": path,
                    "srid": 0,
                    "crs_wkt": srs.ExportToWkt(),
                },
                connection_name="testconn",
            )
            layer, hint = add_layer.open_raster_layer(item)
            self.assertTrue(layer.isValid())
            self.assertIn("overviews", hint.lower())
            self.assertTrue(layer.crs().isValid())
            props = layer.temporalProperties()
            self.assertTrue(props.isActive())
            tr = props.fixedTemporalRange()
            self.assertEqual(
                tr.begin().toString(Qt.DateFormat.ISODate)[:10], "2026-02-01"
            )
            self.assertTrue(
                temporal.apply_raster_temporal_range(layer, "2026-02-01", "2026-02-02")
            )
            QgsProject.instance().addMapLayer(layer)
            group = add_layer.ensure_imagery_group()
            self.assertIsNotNone(group)
            QgsProject.instance().clear()

    def test_crs_mismatch_helper(self):
        add_layer = importlib.import_module(f"{self.pkg}.local_grid.imagery.add_layer")
        self.assertIn(
            "will not line up",
            add_layer.crs_compatible_with_mine_grid("EPSG:3857", True) or "",
        )
        self.assertIsNone(add_layer.crs_compatible_with_mine_grid("EPSG:3857", False))


if __name__ == "__main__":
    unittest.main()
