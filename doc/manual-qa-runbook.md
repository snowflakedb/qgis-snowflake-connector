# Manual QA Runbook for Open Issues

Use this runbook to validate each issue status in a real QGIS + Snowflake environment.

## Environment Baseline
- QGIS: test on at least one modern build (3.44.x) and one older build if possible.
- OS: include macOS for startup/dependency issues.
- Snowflake: account with at least one geospatial table and one non-geospatial table.

## Validation Order (Recommended)
1. Startup/load blockers (#109, #107)
2. Metadata/listing correctness (#83)
3. Data refresh/reload behavior (#110, #101)
4. Export behavior (#73, #102)
5. Compatibility edge case (#6)
6. Feature requests triage (#106, #105, #103, #92)

## Issue-by-Issue Steps

### #109 Plugin load on macOS
1. Install plugin in QGIS.
2. Restart QGIS.
3. Verify plugin loads without `classFactory()` crash.
4. Open Snowflake Data Source Manager tab.

Pass criteria: no startup exception; plugin is usable.

### #107 ExtensionOID / crypto dependency issue
1. Install plugin on mac environment similar to reporter.
2. Start plugin and attempt connection.
3. Check logs for import failures in dependency chain.

Pass criteria: no `ExtensionOID` import crash.

### #83 No tables showing (case sensitivity)
1. Create connection with mixed/lowercase DB/schema naming.
2. Connect via Browser and Data Source Manager.
3. Verify schemas/tables appear.

Pass criteria: tables listed regardless of case in configured names.

### #110 Refresh null attributes
1. Load Snowflake layer into project.
2. Open attribute table and note non-null values.
3. Trigger refresh (Snowflake item action or F5).
4. Reopen attribute table.

Pass criteria: attributes remain populated after refresh.

### #101 Null attributes after reopen
1. Add Snowflake layer.
2. Save project.
3. Close and reopen QGIS project.
4. Open attribute table.

Pass criteria: attributes are populated after reopen (without manual label refresh trick).

### #73 Export from marketplace listing fails
1. Load marketplace geospatial table in QGIS.
2. Run "Export to Snowflake".
3. Check processing result and Snowflake query history.

Pass criteria: no Geo parse error; rows insert successfully.

### #102 SRID missing on export
1. Use source layer with known SRID (including non-4326 case).
2. Export to Snowflake.
3. Run Snowflake SQL to validate SRID of inserted geometries.

Pass criteria: SRID in target data matches expected source SRID handling.

### #6 Data not loading (`QgsField` overload mismatch)
1. Use environment close to original report (older QGIS if available).
2. Load affected table.
3. Monitor task output and logs.

Pass criteria: no `QgsField` constructor overload error.

### #136 Spatial select by layer / selected-feature geometry
1. Add a local province/admin polygon layer (or any polygon layer) to the project.
2. Right-click a large Snowflake spatial table → **Download with spatial filter…**.
3. Choose **Use layer geometry**, pick the polygon layer, confirm SQL preview shows `ST_INTERSECTS` (not a bbox envelope), OK, and verify only intersecting rows load.
4. Select one feature on the polygon layer, reopen the dialog, choose **Use geometry of selected features**, confirm the selection count label, and verify the filtered download matches that feature.
5. With an empty selection and **Selected features** chosen, confirm a clear error and that OK is blocked.
6. (Optional) Use a very dense polygon; confirm the simplify consent prompt appears when WKT is too large, and that declining leaves a clear error while accepting still loads a layer.
7. Save the project with the filtered query layer, reopen, and confirm the layer reloads (URI stores the SQL including WKT).
8. (Optional / GEOGRAPHY) Try a polygon that crosses the antimeridian and confirm Snowflake accepts the predicate or the dialog reports a clear CRS/lon-lat error.
9. **P0 / GEOMETRY bbox SRID:** on a non-4326 `GEOMETRY` table (e.g. SRID 3857), choose **Bounding box**, use canvas or draw extent, confirm the extent labels show `EPSG:3857` (or the column CRS) and the SQL preview wraps WKT with `ST_GEOMETRYFROMWKT(..., 3857)` using projected coordinates (not degrees).
10. **P1 / predicates:** in the dialog, switch the predicate combo through Intersects / Contains / Within / Within distance; confirm the SQL preview updates. For Within distance, leave Distance at 0 and confirm OK is blocked; set a positive distance and confirm `ST_DWITHIN(..., <distance>)` appears.
11. **P1 / Processing:** open **Processing Toolbox → Snowflake → Extract Snowflake table by location**. Run it against a CARTO / `SNOWFLAKE` sample table with a memory polygon filter layer (once with all features, once with selected-only). Confirm the output sink has only matching rows.

Remaining follow-ups (temp-table fallback, UX polish) are tracked in [`issue-136-followups.md`](issue-136-followups.md).

Pass criteria: layer and selection geometry filters work without hand-written SQL; empty selection and oversized WKT produce clear errors; GEOGRAPHY/GEOMETRY/H3 predicates are formed correctly; bbox extents match the column CRS; dialog and Processing share the four predicates.

### Mine maps batch 2 (Snowflake Agent dock, large GPS / topo data)
Requires a Snowflake account with a Cortex Agent, a GEOMETRY table with SRID 0 (mine grid) and a timestamped GPS table (>1M rows). Enable mine grids on the connection first.

**Agent dock**
1. Toolbar/menu **Snowflake Agent...** is visible only when mine grids are enabled; the dock lists agents from `SHOW AGENTS`.
2. Ask a question that returns SQL. Confirm each query card shows the SQL, query id, row count and, for large results, the truncation warning.
3. **Add to map** on a card with `X`/`Y` columns: choose grid points, confirm the layer uses the mine-grid CRS and lines up with an existing SRID 0 layer. Repeat with `LON`/`LAT`: confirm the lat/lon warning is shown and the layer is WGS84.
4. Confirm layers are loaded from re-running the SQL in Snowflake (query history shows a read-only `SELECT`), not from agent rows, and that one layer group is created per question.
5. Ask a follow-up in the same thread, then **New conversation** and confirm the thread resets. Close QGIS mid-request; there must be no crash on unload.
6. Ask for a map with a categorised / graduated / diverging style; confirm it is applied, and that an invalid style falls back to a single symbol.

**Windows, bins, cache, topo** (right-click a table > **Add with extent mode** on a table with a timestamp column)
7. Plain extent mode still works. For **Live window**, pick a 1 h window and optional equipment IDs: QUERY_HISTORY shows `>=`/`<` timestamp predicates plus the extent filter, and panning re-queries only that window.
8. Try a full-day window: it must be refused with a message pointing to bins; nothing is queried.
9. **Local cache**: load a 6 h window; a GeoPackage appears under the QGIS settings dir `snowflake_window_cache`, the layer has a Temporal Controller range and steps in time. Reopen the same window: no Snowflake query is issued.
10. **Density bins**: a 7-day window loads a graduated bin layer from a single aggregate query.
11. **Topo**: pick a survey date and elevation column; layer hides above the minimum scale, is simplified and labels show elevation.
12. Save, close and reopen the project: window layers reload with the same window.

**Z values (B0)**
13. On a trial account, `SELECT ST_ASWKB(TO_GEOMETRY('LINESTRING Z (0 0 1, 10 10 5)'))`: if the WKB contains Z, `$geometry` keeps Z in QGIS (`z($geometry)` label). If Snowflake drops Z, use a Z attribute column and a `z`-based label instead. This cannot be verified without a live account.
14. **Add to QGIS CRS list** (Mine Grids settings) registers the engineering CRS only on explicit click.

Pass criteria: agent layers are always rebuilt from verified SQL; full-day loads are refused; window predicates are pushed to Snowflake; cached windows are reused without a query; mine-grid and lat/lon layers are never silently mixed.

### Mine maps batch 3 (hardening + imagery)
Builds on the batch 2 section above.

**Hardening**
1. On a GPS table with a timestamp column, choose **Plain map-extent loading** and confirm the warning appears; declining leaves nothing loaded. Prefer live/cache/bins.
2. Ask two agent questions in one thread: layers stay in the same group. **Add to map** twice on the same query_id skips the duplicate; **Replace on map** removes the old layer.
3. Cache a window, then re-open with **Re-fetch even if a local cache file exists** checked: QUERY_HISTORY shows a new query. Aged files under `snowflake_window_cache` are removed when the size/age cap is hit.
4. Live window layers expose the timestamp to the Temporal Controller.
5. GEOGRAPHY tables show cache/bins disabled with a reason; live window still works.

**Imagery**
6. With mine grids enabled, expand a connection → **Imagery** → **Add imagery…**. Add a local GeoTIFF/COG in the mine-grid SRID; confirm it lands in an Imagery group under vectors, the overview hint appears for plain GeoTIFF, and the Temporal Controller steps the acquisition date.
7. Add an ArcGIS ImageServer/WMTS URL. If the service CRS is EPSG while the project is engineering, confirm the mismatch warning.
8. Save and reopen the project: file/stage layers reload (stage items re-sign via `snowflake-imagery://`). Stage setup: [`imagery-stage-setup.sql`](imagery-stage-setup.sql). Mark Source C unverified if the trial account has no stage.

Pass criteria: plain full-day loads need confirmation; follow-ups share a group; imagery renders under SRID-0 vectors and survives project reload for Sources A/B (and C when available).

### Mine maps batch 4 (styles, blast atlas, templates)
Builds on batches 1-3. Use a project with SRID 0 drill holes (with a numeric `DEVIATION`), blast polygons with a blast id field and, if available, imagery. Details: [`mine-map-templates.md`](mine-map-templates.md).

1. With mine grids enabled, **Plugins → Snowflake** shows **Apply mine-map style...**, **Export blast atlas PDF...** and **New mine map from template...**; disabling mine grids hides all three.
2. **Apply mine-map style...** on the drill-hole layer with *Over / under-drill*: default tolerance 1.0 shows a grey middle class between -1 and 1, red below and blue above. Change the tolerance to 2.5 and re-apply: the grey class is -2.5 to 2.5. Try a field that does not exist or a polygon layer: a clear message, layer unchanged.
3. Apply *Roads by class*, *Equipment by type* and *Topo contours* to matching layers; confirm categories, distinct marker shapes and elevation labels along contour lines.
4. Set the project CRS to the mine grid, then **Export blast atlas PDF...** with the blast layer, blast id field and an output folder: one `blast_<id>.pdf` per blast. Check the blast label, map extent, legend, scale bar units (project units, not metres by assumption) and the imagery label (lists visible layers of the Imagery group).
5. Repeat with "Only blast ids" set to two ids: only two PDFs. Re-run after editing the layout: your layout edits are kept.
6. **New mine map from template...**: pick a new path, the project opens with the Imagery, Drill and Blast and Site context groups and the atlas layout. Choosing an existing file is refused without overwriting it.
7. Ask the agent for a diverging map whose `map_spec` has a numeric tolerance (if the agent returns one): the neutral grey band appears.

Pass criteria: styles apply with an editable tolerance; atlas export writes one PDF per blast id; the template opens with mine grids enabled and never overwrites a file.

### Mine maps batch 5 (shared styles and Snowflake project storage)
Builds on batches 1-4. Use a trial account with a role that can create a table and stage in a schema, and a second role (or machine) with read-only grants. Findings behind the design: [`mine-maps-sharing-spike.md`](mine-maps-sharing-spike.md); SQL and grants: [`mine-maps-sharing-setup.sql`](mine-maps-sharing-setup.sql); live handover checklist: [`batch-5-live-qa-checklist.md`](batch-5-live-qa-checklist.md). Run on QGIS 3.34, 3.44 and 4.x.

1. With mine grids on, **Plugins → Snowflake → Sharing setup (shared styles and projects)...** shows the DDL for the chosen `DATABASE.SCHEMA`. **Create objects** creates `QGIS_LAYER_STYLES`, the `QGIS_PROJECTS` stage and `QGIS_PROJECT_CATALOG` only after you press it; a role without privileges shows the Snowflake error text and creates nothing. With mine grids off, no sharing menu entries or **Open From / Save To > Snowflake** exist.
2. On a table layer: **Apply mine-map style...** → **Save to Snowflake...** (name, tick default). Repeat with another name; the default moves to the latest. Query `QGIS_LAYER_STYLES`: one row per name, `OWNER` is the saving user.
3. On a second machine/role: **Load shared style...** lists the styles with author and updated time; **Apply** restyles the layer. A read-only role can load but gets a clear error on save.
4. Native route: Layer Properties → Style → Save as Default → *Database* saves to the same table. Native *Load from database* showing an empty list is expected (see the spike).
5. Tamper check: set a row's `QML` to include `<actionsetting .../>`, a non-empty `<mapTip>`, or an `<expressionfields>` virtual field, and load it: it is refused, nothing is applied.
6. Default autoload: enable the checkbox in Sharing setup, add the table again: the default style is applied and no query runs when it is off. Opening a saved project keeps its own styles (the default is not applied during the load), while adding the table to an already saved project applies it.
7. **Project → Save To → Snowflake...**: pick the location and a name. A `.qgz` appears on the stage and a catalog row is added. **Open From → Snowflake...** on another machine with a same-named connection opens it with imagery re-signing (`snowflake-imagery://`) and styles intact; layers reference `connection_name=`, never `authcfg=`.
8. Save again after someone else saved: a prompt names the author and time and asks before overwriting; **No** keeps theirs. Saving over an existing name you never opened also asks.
9. A project with a password or a pre-signed URL in a layer source is refused with the names of the offending settings.
10. **Share project template...** uploads the open project as last saved (preselected when it is a saved local file), the bundled Drill and Blast template, or a `.qgz` under a new name without changing the open project.
11. Live-only checks: stage `PUT`/`GET` over your network, role grants (viewer cannot write), and the shared default style loading through QGIS' own hook on a real layer.

Pass criteria: a style saved on one machine loads on another; a project round-trips through Snowflake with imagery and styles; no secrets in anything stored; nothing is overwritten silently; everything is hidden when mine grids are off.

## Feature Requests (Tracking, Not Pass/Fail Bug Fixes)

- #106 dynamic map-driven query pushdown
- #105 show non-geometry tables
- #103 key pair authentication
- #92 plugin update notification

For these, validate behavior against accepted product decision once implemented.
