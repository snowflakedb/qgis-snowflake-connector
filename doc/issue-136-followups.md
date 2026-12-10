# Issue #136 follow-ups

Backlog of work that follows the shipped "Download with spatial filter" feature
(issue #136: spatial select by layer / selected-feature geometry). Written so a
fresh agent can implement remaining items without re-reading the GitHub issue or
prior chat.

## Status of shipped work

- Dialog [`dialogs/sf_spatial_filter_dialog.py`](../dialogs/sf_spatial_filter_dialog.py)
  supports three filter sources: bounding box (`SOURCE_EXTENT`), layer geometry
  (`SOURCE_LAYER`), and selected features (`SOURCE_SELECTION`).
- Helper [`helpers/geometry_filter.py`](../helpers/geometry_filter.py):
  `collect_filter_geometry` (collect, transform, union, size cap, simplify),
  `format_wkt_sql_literal`, `simplify_to_fit`, `GeometryFilterError`,
  `GeometryFilterTooLargeError`.
- Shared predicates [`helpers/spatial_predicate.py`](../helpers/spatial_predicate.py):
  `PREDICATES`, `PREDICATE_LABELS`, `build_spatial_predicate` (also used by
  spatial join and Extract-by-location).
- Browser entry: `on_download_with_spatial_filter_triggered` in
  [`entities/sf_data_item.py`](../entities/sf_data_item.py) opens the dialog and
  runs `SFConvertSQLQueryToLayerTask`.
- **P0 shipped:** bbox/canvas/draw extents transform via
  `_transform_extent_to_target_crs` using `_target_crs()` (column SRID for
  `GEOMETRY`, else EPSG:4326). Extent field labels show the CRS auth id.
- **P1 shipped:** dialog predicate combo (`ST_INTERSECTS`, `ST_CONTAINS`,
  `ST_WITHIN`, `ST_DWITHIN` + distance) and Processing algorithm
  [`processing/extract_by_location.py`](../processing/extract_by_location.py)
  (`extractbylocation`), registered in
  [`qgis_snowflake_connector_provider.py`](../qgis_snowflake_connector_provider.py).
  It subclasses `ImportFromSnowflakeAlgorithm` via `_extra_where`.
- Tests: [`test/test_geometry_filter.py`](../test/test_geometry_filter.py),
  `test/test_plugin_improvements.py`, `test/test_extent_mode_and_cortex.py`.

## Priority table (P0–P3)

| Pri | Item | Status | Main files |
|---|---|---|---|
| P0 | GEOMETRY bbox SRID alignment | **Shipped** | `dialogs/sf_spatial_filter_dialog.py` |
| P1 | Processing: Extract Snowflake table by location | **Shipped** | `processing/extract_by_location.py`, provider |
| P1 | Predicate choice (dialog and algorithm) | **Shipped** | `helpers/spatial_predicate.py`, dialog, algorithm |
| P2 | Large geometry: temp-table fallback | Open | `helpers/geometry_filter.py` (or new helper), `managers/sf_connection_manager.py`, dialog |
| P3 | UX polish | Open | dialog |

Suggested remaining order: P2, then P3 as batchable polish.

---

## P0 — Correctness: GEOMETRY bbox SRID alignment (shipped)

**Summary.** Extent/canvas/draw filters now transform to `_target_crs()` and keep
coordinates consistent with `ST_GEOMETRYFROMWKT(..., srid)`.

**Acceptance criteria** (met)
- `_transform_extent_to_target_crs` replaces `_transform_extent_to_wgs84`.
- Extent labels show the target CRS auth id.
- GEOGRAPHY / H3 / GEOMETRY-without-SRID still use EPSG:4326 via `_target_crs()`.

---

## P1 — Processing: Extract Snowflake table by location (shipped)

**Summary.** Toolbox algorithm filters a Snowflake table by a QGIS vector layer
(or selection) and writes a feature sink, same download path as Import from
Snowflake.

**Acceptance criteria** (met)
- Registered as `extractbylocation`.
- Inputs: connection, schema, table, geo column, filter layer, selected-only,
  predicate, distance, optional WHERE, limit, output sink.
- Reuses `collect_filter_geometry` + `build_spatial_predicate`.
- Oversized WKT raises a clear Processing error (no simplify consent in batch;
  temp-table path is P2).

---

## P1 — Predicate choice (dialog and algorithm) (shipped)

**Summary.** Shared `PREDICATES` list drives the dialog combo and the algorithm
enum. Argument order is `PRED(table_column, filter_geometry)`.

**Acceptance criteria** (met)
- `ST_INTERSECTS`, `ST_CONTAINS`, `ST_WITHIN`, `ST_DWITHIN` (+ distance > 0).
- Dialog distance field visible only for `ST_DWITHIN`; units labelled
  metres (GEOGRAPHY/H3) or column CRS units (GEOMETRY).
- `spatial_join.py` imports `PREDICATES` from the shared helper.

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
- Optionally wire the same fallback into
  [`processing/extract_by_location.py`](../processing/extract_by_location.py)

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

Read this file, then confirm baseline with
`rg "TEMPORARY|temp.table|GeometryFilterTooLarge" helpers/ dialogs/`. Paste a
prompt such as:

```text
Implement P2 from doc/issue-136-followups.md (temp-table fallback for oversized
filter geometry). Wire it into the spatial-filter dialog first; only add
Processing support if session sharing is solved. Do not implement P3 in this
pass. Update doc/manual-qa-runbook.md if the manual steps change.
```
