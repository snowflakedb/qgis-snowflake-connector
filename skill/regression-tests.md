# Regression Tests

Complete map of what is tested, where, and how to run it. See the mandatory rule in [SKILL.md](SKILL.md#regression-rule-mandatory).

## Layers of testing

| Layer | Where | Needs | Runs in CI |
|-------|-------|-------|------------|
| 1. Pure-Python unit/regression | `test/test_*.py` | Python only (qgis stubbed) | Yes (`.github/workflows/ci.yml`) |
| 2. QGIS-loaded smoke | `test/test_init.py`, `test_translations.py` | QGIS Docker image | Yes (`qgis-docker` job) |
| 3. Live end-to-end | `test/e2e_regression.py` | Running QGIS + real Snowflake connection | No (manual / before release) |
| 4. Manual UI checklist | this file, below | Human at the QGIS GUI | No |

## Layer 1: run before every commit

```bash
python3 -m flake8 . --count --select=E9,F63,F7,F82 --exclude=ui/,scripts/,.git,__pycache__,.cursor,dist,zip_build
for t in test_issue_regressions test_extent_mode_and_cortex test_geometry_filter \
         test_plugin_improvements test_precheck_repo test_query_tag_telemetry \
         test_dependency_stub test_pushdown_optimizations; do
  python3 test/$t.py || exit 1
done
```

(`python3 -m unittest discover -s test` also works but reports 2-3 pre-existing errors for `test_qgis_environment`, `test_translations` and one `test_issue_regressions` rect test when `qgis` is not importable; compare against `git stash` before treating them as new.)

## Layer 3: live end-to-end suite (`test/e2e_regression.py`)

Runs inside QGIS against a saved plugin connection. Tiers:

| Class | Opt-in | What it covers |
|-------|--------|----------------|
| `TestPluginInstall` | no | plugin active and not the dependency stub; `snowflake-connector-python`/`cryptography`/`pyOpenSSL` import (GEN_EMAIL regression); data provider `snowflakedb`; 7 Processing algorithms; Browser + Data Source Manager providers; toolbar/menu actions (Cortex honours `show_cortex_tools`); invalid URI does not crash; dependency message shows a real command |
| `TestLiveReadOnly` | no | connection + `SELECT`; session `QUERY_TAG` is JSON; schema/table iterators; GEOGRAPHY layer (CRS, fields, count, geometries, extent); filter-rect request; `extent_mode=1`; `setSubsetString`; selection; read-only without primary key; `load_all_rows=1`; attribute-only layer; `sql_query=` layer; GEOMETRY layer (skipped if no non-empty GEOMETRY table); Execute SQL (success and error reporting); Import with `LIMIT`/`WHERE`; Extract by location |
| `TestLiveWrite` | `write=True` | scratch schema `QGIS_E2E_<ts>_<rand>`, dropped at the end: Export GEOGRAPHY; Export GEOMETRY/3857 + reload; special strings/NULL round trip (quotes, commas, newlines, `\N`, unicode, emoji); editable layer with primary key; add/change attribute/change geometry/delete + commit; same-table export blocked; Snowflake-layer to new table; Import `WHERE`; Extract by location (intersects / within / within-distance); Buffer; Spatial join; H3 index + H3 layer load + H3 smart export (index column preserved); `OVERWRITE=False` does not replace |
| `TestLiveCortex` | `cortex=True` | Cortex model list, Ask-Snowflake prompt, `AI_COMPLETE`, `extract_sql`, `EXPLAIN` of the generated SQL (spends credits) |

### Run it

Configuration is `CONFIG` in the module (or `SF_E2E_*` environment variables; see the module docstring). From the QGIS Python console, or the QGIS MCP `execute_code` tool:

```python
import importlib.util, sys
spec = importlib.util.spec_from_file_location("e2e_regression", "/path/to/repo/test/e2e_regression.py")
m = importlib.util.module_from_spec(spec); sys.modules["e2e_regression"] = m; spec.loader.exec_module(m)
m.CONFIG.update(connection="MY_CONN", write=False, cortex=False)
m.run()                                    # everything enabled by CONFIG
m.run(only="TestLiveReadOnly.test_geography")   # a batch (substring or list of substrings)
```

Batch mode for hosts with a per-call time limit (write tier, which creates one scratch schema shared by the tests):

```python
m.run(only=["test_01_", "test_02_"], keep_scratch=True)   # creates the schema, keeps it
m.run(only=["test_04_", "test_05_"], keep_scratch=True)   # reuse the SAME module object `m`
m.cleanup()                                               # DROP the scratch schema, restore patches
```

If a session dies mid-way, drop leftovers with `SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE STARTSWITH(SCHEMA_NAME, 'QGIS_E2E_')` and `DROP SCHEMA ... CASCADE` (only `QGIS_E2E_*`).

Notes:

- The suite patches the "trusted action" consent prompt (it plays the user) and restores it at the end. It never deletes anything outside its own scratch schema.
- `execute_code` (QGIS MCP) times out per call, so the suite runs in batches. Hosts with a per-call time limit (the tool aborts long calls with `_CodeDeadline` mid-query) need batches: use `only=[...]` with 3-4 tests per call. If a run is interrupted, call `sys.modules["e2e_regression"].tearDownModule()` before re-running.
- Connections that require MFA/TOTP cannot be used headlessly; pick a password or key-pair connection.
- The write tier needs `CREATE SCHEMA` on the connection's database.

## Layer 4: manual UI checklist (cannot be automated headlessly)

Run on a clean QGIS profile for releases:

- [ ] Install from ZIP (`python scripts/build_package.py`), no second plugin appears
- [ ] Without `snowflake-connector-python`: stub shows the message-bar **Install dependencies** button; click installs in the background, restart enables the plugin; Plugins menu entry exists
- [ ] Add a connection for each auth type (password, SSO, key pair); edit; delete
- [ ] Browser panel: connection > schema > table expands; add layer; filter / spatial filter download; refresh
- [ ] Data Source Manager > Snowflake tab: add layers, create schema/table dialogs
- [ ] Execute SQL dialog: result layer created, geometry column auto-detected, zoom to result
- [ ] Layer attribute table: sort, filter, field calculator on an editable layer
- [ ] Edit session on a primary-key layer: add, modify, delete, save, undo
- [ ] Project save/reopen: layers reload (no credentials stored in the `.qgz`, `authcfg` token used)
- [ ] Processing Toolbox: each algorithm dialog opens, validates, runs from the GUI
- [ ] Export to Snowflake dialog: connection/db/schema/table combo, confirmation prompt appears
- [ ] Cortex: Ask Snowflake (question to SQL), Map brief (canvas image to brief, layout label, project note)
- [ ] Locator bar finds Snowflake tables; expression functions registered
- [ ] Plugin unload/reload leaves no duplicate toolbar buttons or menu entries

## Feature to test map

When you add something, add the test in the matching row (and update this table):

| Area | Add tests to |
|------|--------------|
| URI parsing, SQL builders, helpers | `test/test_issue_regressions.py`, `test_pushdown_optimizations.py`, `test_geometry_filter.py` |
| Cortex prompts/parsing | `test/test_extent_mode_and_cortex.py` |
| Dependencies / stub / installer | `test/test_dependency_stub.py` |
| Telemetry / QUERY_TAG | `test/test_query_tag_telemetry.py` |
| Repo hygiene, packaging | `test/test_precheck_repo.py` |
| Anything touching Snowflake behaviour, providers, Processing algorithms, export/edit paths | `test/e2e_regression.py` (new test method in the matching tier) |
| UI-only behaviour | the manual checklist above |
