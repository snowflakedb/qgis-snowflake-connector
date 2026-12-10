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

### Pushdown round 2 (temporal filters, bulk export, slimmer fetch, edits)
1. **Temporal filter:** on a Snowflake layer with a datetime column, enable layer temporal properties (feature date/time from field) and run the temporal controller animation. In Snowflake query history, confirm each frame's query has `TIMESTAMP_NTZ_FROM_PARTS(...)` in the WHERE clause (not an unfiltered fetch).
2. **Bulk export:** export a ~100k-feature layer with Export to Snowflake into a GEOGRAPHY target and again into a GEOMETRY (non-4326) target. Compare duration with the previous build and confirm `Rows Inserted` equals the source feature count. In query history expect one `PUT`, one `COPY INTO` and one `REMOVE`; run `LIST @~/qgis_export/` afterwards and confirm it is empty. Include a layer with NULL attributes, dates/datetimes, booleans and a VARIANT column.
3. **Export fallback / cancel:** cancel an export while rows are being written and confirm nothing was inserted. Optionally block the PUT (e.g. restricted network) and confirm the log shows the fallback to INSERT and the export still completes.
4. **Capped layer query profile:** open a large table that is capped (sampled) in QGIS and, in the Snowflake Query Profile of the feature fetch, confirm `ST_ASWKB` / H3 boundary functions run on about N rows (the cap), not on the full table. Confirm no `ROW_NUMBER` appears in the query text.
5. **Mixed geometry types:** on a GEOGRAPHY column that mixes points and polygons, confirm each per-type layer shows only its own features and the count matches the layer.
6. **Min/max pushdown:** apply a graduated renderer on a numeric field and a layer with a definition query; confirm the classification runs `SELECT MIN(...)` / `SELECT MAX(...)` (with the definition query's WHERE) rather than scanning all features.
7. **Edits round trip (PK table):** add several features, change geometries of several features, change attributes of several features (some with the same columns, some different), delete a few. Confirm one batched statement per kind in query history and that the data matches in Snowflake after save.

## Feature Requests (Tracking, Not Pass/Fail Bug Fixes)

- #106 dynamic map-driven query pushdown
- #105 show non-geometry tables
- #103 key pair authentication
- #92 plugin update notification

For these, validate behavior against accepted product decision once implemented.
