---
name: qgis-snowflake-plugin
description: Architecture and contributor guide for the QGIS Snowflake Connector plugin. Use when adding features, fixing bugs, writing tests, understanding data flow, or troubleshooting the plugin. Covers connection management, data providers, H3/geography handling, the export algorithm, UI dialogs, and packaging.
---

# QGIS Snowflake Connector -- Contributor Skill

## Repository Layout

```
__init__.py                          # classFactory entry point, dependency checks
qgis_snowflake_connector.py          # Plugin class (initGui / unload / update check)
qgis_snowflake_connector_algorithm.py # "Export to Snowflake" processing algorithm
qgis_snowflake_connector_provider.py  # Processing provider registration
processing/                           # Import, Extract-by-location, SQL, join, buffer, H3

managers/
  sf_connection_manager.py           # Singleton Snowflake connection pool

providers/
  sf_vector_data_provider.py         # Core data provider (fields, features, extent)
  sf_feature_iterator.py             # Feature fetching + H3 polygon conversion
  sf_feature_source.py               # Feature source wrapper
  sf_data_source_provider.py         # Thin query executor for algorithms
  sf_data_item_provider.py           # Browser panel provider
  sf_source_select_provider.py       # Data Source Manager integration
  sf_metadata_provider.py            # Provider metadata (encodeUri/decodeUri)

entities/
  sf_data_item.py                    # Browser tree items (connections/schemas/tables)

helpers/
  sql.py          # quote_identifier, quote_literal, qualified_table_name
  geometry_filter.py # Layer/selection → WKT for spatial filter (#136)
  spatial_predicate.py # Shared ST_* predicate builder (dialog + Processing)
  utils.py        # Settings, auth, URI parsing, dependency version check
  mappings.py     # Snowflake type -> QMetaType/QgsWkbTypes maps
  limits.py       # Row-fetch limits (DEFAULT_ROW_LIMIT, H3_ROW_LIMIT)
  data_base.py    # Schema/table DDL helpers, INFORMATION_SCHEMA queries
  layer_creation.py # Build QgsVectorLayer from query results
  wrapper.py      # parse_uri (delegates to provider metadata)
  messages.py     # UI message boxes
  toolbar.py      # Toolbar URI helpers (extent_mode toggle)
  cortex.py       # Cortex prompt builders / SQL extract / Map brief sections
  map_capture.py  # Canvas PNG render + Map brief layer context / view checks
  map_stage.py    # Session-scoped local PNG for Map brief images
  map_outputs.py  # Print layout label + project notes outputs

dialogs/
  sf_connection_string_dialog.py     # Connection settings (auth, key pair, SSO)
  sf_data_source_manager_widget.py   # Data Source Manager tab
  sf_sql_query_dialog.py             # SQL query execution dialog
  sf_spatial_filter_dialog.py        # Download with spatial filter (#136)
  sf_ask_dialog.py                   # Ask Snowflake (Cortex) question -> SQL
  sf_map_brief_dialog.py             # Map brief (Cortex)
  sf_new_table_dialog.py / sf_new_schema_dialog.py

tasks/
  sf_connect_task.py                 # Background connection task
  sf_convert_column_to_layer_task.py # Column -> map layer
  sf_convert_sql_query_to_layer_task.py
  sf_execute_sql_query_task.py
  sf_cortex_complete_task.py         # AI_COMPLETE (text)
  sf_map_brief_task.py               # AI_COMPLETE(TO_FILE BINARY) against MapImageSession

ui/    # Generated PyQt .py/.ui files (do NOT hand-edit .py files)
test/  # Regression tests (see testing section below)
```

## Key Concepts

### URI Format

Every Snowflake layer is identified by a URI string with space-separated key=value pairs:

```
connection_name=MyConn schema_name=PUBLIC table_name=CITIES
srid=4326 geom_column=GEOM geometry_type=Point
geo_column_type=GEOGRAPHY primary_key=ID
```

Optional flags:

- `load_all_rows=1` — skip the random sample cap
- `single_geom_layer=1` — column has a single geometry family
- `extent_mode=1` — map-extent loading (#106): per-render `ST_INTERSECTS` + LIMIT, no shared feature cache
- empty `geom_column` / `geo_column_type` — attribute-only table layer (#105)
- `sql_query=…` — one-shot SQL layer (Execute SQL / Download with spatial filter)

Parsed by `helpers/wrapper.py:parse_uri()` and `helpers/utils.py:decodeUri()`.

### Geometry Column Types (geo_column_type)

| Value | Meaning | Provider subclass |
|-------|---------|-------------------|
| `GEOGRAPHY` | Snowflake native geography (WGS84) | `SFGeoVectorDataProvider` |
| `GEOMETRY` | Snowflake native geometry (any SRID) | `SFGeoVectorDataProvider` |
| `NUMBER` | H3 cell index stored as integer | `SFH3VectorDataProvider` |
| `TEXT` | H3 cell index stored as hex string | `SFH3VectorDataProvider` |

The factory method `SFVectorDataProvider.createProvider()` dispatches based on `geo_column_type`.

### H3 Architecture (TEXT-normalized)

H3 is handled entirely via Snowflake server-side functions. The Python `h3` package is **not** a dependency.

**Normalization**: NUMBER H3 columns are converted to hex strings via `H3_INT_TO_STRING()` in the feature iterator SELECT. Internally, the plugin always works with TEXT (hex string) H3 values. This avoids float precision loss (64-bit int → 53-bit Double) and eliminates NUMBER/TEXT branching.

**Rendering**: `ST_ASWKB(H3_CELL_TO_BOUNDARY(col))` returns WKB polygons from Snowflake. The standard `geometry.fromWkb()` path is used — no special H3 branch.

**Export**: H3 layers always create a TEXT column. Values are always quoted with `quote_literal()`.

**Detection**: `filter_geo_columns()` checks `INFORMATION_SCHEMA.COLUMNS` for NUMBER/TEXT columns with "h3" in the COMMENT, then validates with `H3_IS_VALID_CELL()`. The SQL query task always sets `geo_column_type="TEXT"` for H3.

### Type Mappings

`helpers/mappings.py` defines two key dicts:

- `mapping_snowflake_qgis_type` -- Snowflake SQL type name -> `QMetaType.Type`
- `SNOWFLAKE_METADATA_TYPE_CODE_DICT` -- Snowflake type code (int) -> QMetaType

NUMBER maps to Double, TEXT/VARCHAR to QString. Be aware that H3 cell indices stored as NUMBER lose precision when converted to float (53-bit mantissa vs 64-bit int).

## Data Flow Details

For deep dives into specific subsystems, see the companion files:

- [connection-manager.md](connection-manager.md) -- Connection lifecycle, auth types, reconnect, QUERY_TAG telemetry
- [data-providers.md](data-providers.md) -- Provider hierarchy, fields, features, H3 conversion
- [export-algorithm.md](export-algorithm.md) -- Export to Snowflake, H3-aware export, VARIANT handling
- [regression-tests.md](regression-tests.md) -- Test layers, live end-to-end suite, manual UI checklist
- [troubleshooting.md](troubleshooting.md) -- Common errors, debugging strategies, known issues

## Regression rule (mandatory)

Whenever a new feature or capability is added (or existing behaviour changes), you MUST:

1. **Add or update tests** for it: pure-Python tests in `test/test_*.py` and, for anything that touches Snowflake, providers, Processing algorithms, export/edit paths, dependencies or QGIS registration, a test in `test/e2e_regression.py` (plus a line in the manual checklist if it is UI-only).
2. **Run the regression tests before declaring the work done**: the Layer 1 commands, and the live suite (`test/e2e_regression.py`, at least the install and read-only tiers; the write tier too when export/edit/Processing-write code changed) as described in [regression-tests.md](regression-tests.md). Do not claim "end-to-end tested" unless the live suite was actually run; state which tiers ran and which were skipped (and why, e.g. MFA connection, write tier not approved).
3. **Report results honestly**: list tiers run, pass/fail/skip counts, and anything not covered. Never run write-tier tests against an account without the owner's go-ahead.

## Testing

Full map of test layers, how to run the live suite, and the manual UI checklist: [regression-tests.md](regression-tests.md).

Tests live in `test/test_issue_regressions.py` and `test/test_extent_mode_and_cortex.py`. They use source-file assertions and pure-helper unit tests (no Snowflake connection needed):

```bash
python -c "
import sys, types
qgis = types.ModuleType('qgis')
sys.modules['qgis'] = qgis
import unittest
loader = unittest.TestLoader()
suite = loader.discover('test', pattern='test_issue_regressions.py', top_level_dir='.')
runner = unittest.TextTestRunner(verbosity=2)
result = runner.run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
"
```

The `qgis` module must be stubbed because the test environment has no QGIS runtime.

## Packaging

Preferred local build (root folder is **always** `qgis-snowflake-connector/` — never versioned):

```bash
python scripts/build_package.py -o /tmp/dist
```

Writes `qgis-snowflake-connector.zip` by default (Install from ZIP). Pass `--also-versioned` for an extra `qgis-snowflake-connector-<version>.zip` (release archives). Exits non-zero if the ZIP root is not exactly `qgis-snowflake-connector/`. That stable root is what makes QGIS upgrade the existing plugin instead of installing a second one.

Tagged releases: push a tag `vX.Y.Z` that matches `metadata.txt` `version`. The `.github/workflows/release.yml` workflow runs `build_package.py --also-versioned`, attaches both ZIPs, and re-checks the zip root.

Manual packaging (must have a root folder matching the plugin directory name):

```bash
rm -rf /tmp/build && mkdir -p /tmp/build/qgis-snowflake-connector
rsync -a --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' \
  __init__.py metadata.txt icon.png favicon-32x32.webp \
  qgis_snowflake_connector.py qgis_snowflake_connector_algorithm.py \
  qgis_snowflake_connector_provider.py \
  helpers managers providers entities enums dialogs ui assets tasks scripts help \
  /tmp/build/qgis-snowflake-connector/
cd /tmp/build && zip -r output.zip qgis-snowflake-connector/
```

Common packaging mistakes:
- Missing root folder -> "No root folder was found inside"
- Missing `tasks/` or other directories -> ImportError on load
- Trailing `/` on rsync directory args flattens structure
- Installing GitHub’s auto source archive instead of the CI-built ZIP

## SQL Safety

All identifiers must use `quote_identifier()`, all literals must use `quote_literal()`. Both are in `helpers/sql.py`. Use `qualified_table_name(db, schema, table)` for fully-qualified references. Never use f-string interpolation for user-supplied names without quoting.
