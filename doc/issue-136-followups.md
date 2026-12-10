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
| P2 | Large geometry: temp-table fallback | **Shipped** | `helpers/filter_temp_table.py`, dialog, extract-by-location |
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

## P2 — Large geometry: temp-table fallback (shipped)

**Summary.** When inline WKT exceeds the cap (simplify declined or still too
large), the dialog offers uploading the filter geometry to a session
`TEMPORARY` table. Processing Extract-by-location auto-uploads on
`GeometryFilterTooLargeError`.

**Implementation**
- [`helpers/filter_temp_table.py`](../helpers/filter_temp_table.py): create /
  subquery / drop helpers using bound-parameter INSERT.
- Dialog consent in `_offer_temp_table_upload`; `get_parameters()` creates the
  table; Browser task cleanup drops it on completed/terminated.
- Extract-by-location uses the same helpers and drops in `processAlgorithm`
  `finally`.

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
