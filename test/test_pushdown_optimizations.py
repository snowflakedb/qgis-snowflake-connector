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


if __name__ == "__main__":
    unittest.main()
