# Issue #136 follow-ups

Backlog of work that follows the shipped "Download with spatial filter" feature
(issue #136: spatial select by layer / selected-feature geometry). Written so a
fresh agent can implement P0 or P1 without re-reading the GitHub issue or prior
chat.

## Status of shipped work

- Dialog [`dialogs/sf_spatial_filter_dialog.py`](../dialogs/sf_spatial_filter_dialog.py)
  supports three filter sources: bounding box (`SOURCE_EXTENT`), layer geometry
  (`SOURCE_LAYER`), and selected features (`SOURCE_SELECTION`).
- Helper [`helpers/geometry_filter.py`](../helpers/geometry_filter.py):
  `collect_filter_geometry` (collect, transform, union, size cap, simplify),
  `format_wkt_sql_literal`, `simplify_to_fit`, `GeometryFilterError`,
  `GeometryFilterTooLargeError`.
- Browser entry: `on_download_with_spatial_filter_triggered` in
  [`entities/sf_data_item.py`](../entities/sf_data_item.py) opens the dialog and
  runs `SFConvertSQLQueryToLayerTask`.
- Predicate is hard-coded to `ST_INTERSECTS` in
  `SFSpatialFilterDialog._spatial_predicate`:
  - `GEOMETRY` with SRID: `ST_GEOMETRYFROMWKT(wkt, srid)`
  - `GEOMETRY` without SRID: `ST_GEOMETRYFROMWKT(wkt)`
  - `NUMBER` / `TEXT` (H3): `H3_CELL_TO_BOUNDARY(col)` vs `TO_GEOGRAPHY(wkt)`
  - otherwise (`GEOGRAPHY`): `TO_GEOGRAPHY(wkt)`
- Existing tests: [`test/test_geometry_filter.py`](../test/test_geometry_filter.py),
  plus dialog coverage in `test/test_plugin_improvements.py` and
  `test/test_extent_mode_and_cortex.py`.
- **Known gap:** the geometry-source path transforms to `_target_crs()` (column
  SRID for `GEOMETRY`), but the bbox path (`_use_canvas_extent`,
  `_use_layer_extent`, `_on_drawn_extent`) always calls
  `_transform_extent_to_wgs84`, then wraps the WKT with the column SRID.

## Priority table (P0–P3)

| Pri | Item | Effort | Main files |
|---|---|---|---|
| P0 | GEOMETRY bbox SRID alignment | S | `dialogs/sf_spatial_filter_dialog.py` |
| P1 | Processing: Extract Snowflake table by location | M | `processing/extract_by_location.py` (new), `qgis_snowflake_connector_provider.py` |
| P1 | Predicate choice (dialog and algorithm) | S–M | dialog, shared predicate helper, new algorithm |
| P2 | Large geometry: temp-table fallback | L | `helpers/geometry_filter.py` (or new helper), `managers/sf_connection_manager.py`, dialog |
| P3 | UX polish | S each | dialog |

Suggested order: P0, then P1 predicate list and P1 algorithm together, then P2,
then P3 as batchable polish.

---

## P0 — Correctness: GEOMETRY bbox SRID alignment

**Summary.** For `GEOMETRY` columns with a non-4326 SRID, extent/canvas/draw
filters are transformed to EPSG:4326 but then wrapped as
`ST_GEOMETRYFROMWKT(wkt, <srid>)`. The coordinates and the SRID disagree, so
the filter is wrong. The geometry-source path already uses `_target_crs()`.

**Acceptance criteria**
- `_transform_extent_to_wgs84` is replaced by `_transform_extent_to_target_crs`
  using the same `_target_crs()` as the geometry path.
- For `geo_column_type="GEOMETRY"`, `srid=3857`, a canvas/layer/draw extent
  produces WKT in EPSG:3857 and SQL containing `ST_GEOMETRYFROMWKT(..., 3857)`.
- `GEOGRAPHY`, H3 (`NUMBER`/`TEXT`) and `GEOMETRY` without SRID still produce
  EPSG:4326 extents (`_target_crs()` already falls back to 4326).

**Key files**
- [`dialogs/sf_spatial_filter_dialog.py`](../dialogs/sf_spatial_filter_dialog.py):
  `_transform_extent_to_wgs84`, `_use_canvas_extent`, `_use_layer_extent`,
  `_on_drawn_extent`, `_target_crs`, `_spatial_predicate`, `build_sql`.

**Implementation notes**
- Rename and take `QgsCoordinateReferenceSystem` from `self._target_crs()`
  instead of the hard-coded `EPSG:4326`. Update all three call sites.
- The extent edit fields are labelled lon/lat in the UI; when the target CRS is
  projected, update the labels or tooltip (for example "X/Y in EPSG:3857").
- Check `_validate_and_accept` and `is_valid_lonlat_extent` usage so projected
  coordinates are not rejected by lon/lat range checks.
- Mind the `transformBoundingBox` caveat: it is an envelope of the transformed
  box, which is acceptable for a bbox filter.

**Test plan**
- Unit test `build_sql` with a stubbed dialog (`geo_column_type=GEOMETRY`,
  `srid=3857`, extent fields in 3857): WKT coordinates are in metres and the SQL
  ends in `, 3857)`.
- Same for `GEOGRAPHY`: coordinates remain degrees.
- Manual: QA runbook #136 plus a bbox run on a 3857 `GEOMETRY` table.

---

## P1 — Processing: Extract Snowflake table by location

**Summary.** Offer the same filter without the dialog, usable in models and
batch runs; mirrors QGIS "Extract by location".

**Acceptance criteria**
- New algorithm registered in the provider and visible in the Processing
  Toolbox.
- Inputs: connection, schema, table, geo column, feature source (with
  "selected features only" flag), optional WHERE, limit, predicate enum
  (default `ST_INTERSECTS`, see next item).
- Output is a feature sink or a Snowflake query layer, consistent with
  [`processing/import_from_snowflake.py`](../processing/import_from_snowflake.py).
- Works for `GEOGRAPHY`, `GEOMETRY` (SRID aware) and H3 columns.

**Key files**
- New `processing/extract_by_location.py`
- [`qgis_snowflake_connector_provider.py`](../qgis_snowflake_connector_provider.py):
  import and `self.addAlgorithm(...)` in `loadAlgorithms` (next to
  `SpatialJoinAlgorithm`, `BufferTableAlgorithm`, `H3IndexAlgorithm`).
- Reuse `collect_filter_geometry` from `helpers/geometry_filter.py`.

**Implementation notes**
- Do not duplicate the predicate builder in the dialog. Extract
  `_spatial_predicate` into a shared helper (for example
  `helpers/spatial_predicate.py`) taking `geo_column_type`, `srid`, quoted
  column, WKT literal, predicate and optional distance. The dialog and the
  algorithm both call it.
- Determine the column type and SRID the same way the browser item does for the
  dialog (see `on_download_with_spatial_filter_triggered` in
  `entities/sf_data_item.py`).
- Reuse the `predicate_has_statement_breakers` check from `helpers/sql.py` for
  the WHERE input.
- Feature source parameter: `QgsProcessingParameterFeatureSource` gives
  `selectedFeaturesOnly` support; `collect_filter_geometry` currently takes a
  layer, so either accept a source-to-layer adapter or add a source-based entry
  point.

**Test plan**
- Unit tests for SQL generation (all column types x predicate).
- Parameter validation tests (missing connection, empty geometry source).
- One live run against a `SNOWFLAKE` / CARTO table with a memory polygon source.

---

## P1 — Predicate choice (dialog and algorithm)

**Summary.** Intersects-only is limiting. `processing/spatial_join.py` already
defines `PREDICATES`.

**Acceptance criteria**
- Shared predicate list: `ST_INTERSECTS`, `ST_CONTAINS`, `ST_WITHIN`,
  `ST_DWITHIN` (with a distance).
- Dialog has a predicate combo (and a distance field shown only for
  `ST_DWITHIN`); the new algorithm has the same options.
- `ST_DWITHIN` without a distance gives a clear validation error in both.
- SQL preview reflects the chosen predicate.

**Key files**
- [`processing/spatial_join.py`](../processing/spatial_join.py): existing
  `PREDICATES` and distance validation (`ST_DWITHIN requires a Distance`).
- Dialog `_spatial_predicate`, `build_sql`, `_validate_and_accept`.
- Shared helper from the item above.

**Implementation notes**
- Move `PREDICATES` into the shared helper and import it from `spatial_join.py`
  to avoid two lists drifting apart.
- `ST_DWITHIN` distance is in metres for `GEOGRAPHY`; for `GEOMETRY` it is in the
  column's CRS units. Label accordingly and document it.
- H3 columns: apply the predicate to `H3_CELL_TO_BOUNDARY(col)`.
- Argument order matters for `ST_CONTAINS`/`ST_WITHIN`: define whether
  "column contains filter" or "filter contains column" and label the UI
  clearly (for example "Table feature is within filter geometry").

**Test plan**
- SQL preview/unit tests for each predicate and column type.
- `ST_DWITHIN` with missing/zero/negative distance raises a validation error.

---

## P2 — Large geometry: temp-table fallback

**Summary.** Inline WKT plus simplify still fails for province-scale dense
boundaries (called out in #136). Fall back to uploading the filter geometry to a
session `TEMPORARY` table and referencing it in a subquery.

**Acceptance criteria**
- When WKT exceeds the cap (user declines simplify, or simplify fails), the
  dialog offers the temp-table path instead of just failing.
- Filter geometry is written to a `TEMPORARY` table with a single
  `GEOGRAPHY`/`GEOMETRY` column; the predicate becomes
  `ST_INTERSECTS(src, (SELECT geom FROM <temp>))` or an equivalent join.
- User consent and the connection's trust policy are checked before any write.
- Best-effort `DROP TABLE` after success, cancel and error.
- No leftover tables after success/cancel where possible.

**Key files**
- New helper near [`helpers/geometry_filter.py`](../helpers/geometry_filter.py)
- [`managers/sf_connection_manager.py`](../managers/sf_connection_manager.py):
  `execute_query` / `execute_query_with_params` (the same session must be used
  for create, query and drop, since temp tables are session-scoped)
- Dialog `_refresh_filter_geometry` / `_validate_and_accept`

**Implementation notes**
- Session scoping is the main risk: the download task must run on the same
  Snowflake session/connection as the temp-table creation, or the table is
  invisible. Verify how `SFConvertSQLQueryToLayerTask` opens connections before
  choosing the design. If the session cannot be shared, use a short-lived
  regular table in a scratch schema instead and say so in the consent text.
- Pass the WKT as a bound parameter (`execute_query_with_params`) rather than
  inlining it; the statement size limit is what we are avoiding.
- Parsing very large WKT may still hit limits; consider chunked inserts of
  per-feature geometries and a `ST_COLLECT` / `ST_UNION_AGG` subquery.

**Test plan**
- Unit tests with a mocked connection: statements issued in order
  (create, insert, query, drop); drop runs on failure paths.
- Manual: dense polygon that fails inline succeeds through the temp table; list
  tables afterwards to confirm cleanup.

---

## P3 — UX polish (batchable later)

- Listen to the layer's `selectionChanged` to refresh the selection count and the
  cached WKT while the dialog is open.
- "Use active layer" / "Use current selection" shortcuts.
- Optional pre-OK `COUNT(*)` estimate.
- Remember the last filter source in plugin QSettings.

Each item is independent and small; one PR can bundle them. Disconnect signals
on dialog close (`reject`/`accept`) to avoid dangling connections.

---

## Out of scope / non-goals

- No change to the existing layer/selection geometry path beyond what the items
  above require.
- No server-side geometry upload for small filters; inline WKT stays the default.
- No new spatial operators beyond the four listed predicates.
- Not handling multi-layer filter unions in one dialog run.

## How to resume in a fresh agent session

Read this file, then confirm baseline line references with
`rg "_transform_extent_to_wgs84|_spatial_predicate" dialogs/`. Paste a prompt
such as:

```text
Implement P0 and P1 from doc/issue-136-followups.md.
Start with P0 (GEOMETRY bbox SRID alignment) with tests in test/, then extract a
shared predicate helper and add the predicate combo to the dialog, then add the
Processing algorithm "Extract Snowflake table by location" and register it in
qgis_snowflake_connector_provider.py. Do not implement P2/P3 in this pass.
Update doc/manual-qa-runbook.md if the manual steps change.
```
