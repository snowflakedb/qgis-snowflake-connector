# Snowflake Connector for QGIS

[![License Apache-2.0](https://img.shields.io/:license-MIT-brightgreen.svg)](https://spdx.org/licenses/MIT.html)

## Introduction
This package includes the Snowflake Connector for QGIS.

The Snowflake Connector for QGIS provides an interface for open-source GIS application QGIS that can connect to Snowflake and perform all standard operations. It provides a connection via [Python connector](https://github.com/snowflakedb/snowflake-connector-python).

## Installation
The plugin can be installed using the QGIS plugin manager.
- Go to `Plugins` > `All`, search for `Snowflake Connector for QGIS` and click `Install Plugin`.

For a tagged release ZIP (built by CI, not GitHub’s auto source archive), open [Releases](https://github.com/snowflakedb/qgis-snowflake-connector/releases), download **qgis-snowflake-connector.zip**, then use **Plugins → Install from ZIP**.

> **Upgrading an existing installation:** after updating the plugin to a new version, fully restart QGIS. QGIS registers the Snowflake vector data provider once per session and cannot replace it while running, so a running session keeps using the previously loaded provider code until QGIS is restarted. The plugin logs a warning in the `Snowflake Plugin` message log when a restart is required to finish an upgrade.

## Connect
1. Install the plugin (see above).
2. Go to **Layer → Data Source Manager**, choose **Snowflake**, and create a connection.
<img src ='assets/data_source_manager.png'  width=700>

3. Add connection details and choose Connection type (default or SSO).
<img src ='assets/new_connection.png'  width=500>
You can get your account locator here:
<img src ='assets/account_locator.png'  width=700>
Note: Sometimes, the account locator would look like locator.region.azure. For example snowflake.west-europe.azure or abc12345.us-east-1.

## Load a table
In the Browser (or Data Source Manager), open your connection, expand a schema, and double-click a spatial table to add it as a Snowflake layer. After load, the map zooms to the layer extent when it is available.
<img src ='assets/snowflake_qgis.jpg'  width=800>

A **Snowflake** toolbar (and **Plugins → Snowflake**) also provides Execute SQL, Reload from Snowflake, map-extent toggle, Ask Snowflake, and Map brief.

## Large tables (map-extent loading)
For tables too large to sample wholesale, right-click a spatial table in the Browser and choose **Add with map-extent loading**. The layer URI includes `extent_mode=1`. Each map render issues a query filtered to the current canvas rectangle with a per-request row LIMIT. Results are capped, so a dense view may show a truncated subset; selection and feature ids are per query and these layers are read-only. Warehouse cost still depends on clustering and pruning—`ADD SEARCH OPTIMIZATION ON GEO(<geom_column>)` helps. You can also toggle this mode from the toolbar for an existing Snowflake layer (tooltip: *fetch only the visible map area*).

**H3:** when an H3 table exceeds the H3 row cap (~500k), Browser and Data Source Manager adds enable map-extent loading automatically (no random full-table sample).

### Oversized spatial tables
When a non-H3 spatial table exceeds the row cap, the plugin offers four choices:

| Choice | Behaviour |
| --- | --- |
| **Load sample of visible extent** (default) | Random `SAMPLE` of rows that `ST_INTERSECTS` the current map view. **Panning or zooming re-samples the new view** (not a one-shot fixed sample). If no canvas extent is available, falls back to a whole-table sample. |
| **Load with live map-extent loading** | Same as **Add with map-extent loading** / toolbar toggle: each render fetches the visible rectangle with a per-request `LIMIT`. |
| **Load all rows** | Full table (slow / memory-intensive). |
| **Cancel** | Do nothing. |

Already-open sampled (limited) layers also re-fetch the current map rectangle on pan/zoom instead of serving a sparse global sample. For dense AOIs, prefer live map-extent loading and add `ADD SEARCH OPTIMIZATION ON GEO(<geom_column>)` on the Snowflake table.

## One-shot spatial filter
For a filtered download (not live map-extent loading), right-click a spatial table and choose **Download with spatial filter…**. Choose a filter source:

- **Bounding box** — current map canvas, another layer’s envelope, or a rectangle drawn on the map (coordinates are transformed to the Snowflake column CRS; for `GEOMETRY` that is the column SRID, otherwise EPSG:4326)
- **Layer geometry** — real geometries from a project vector layer (points, lines, or polygons)
- **Selected features** — only the selected features on that layer

Choose a spatial predicate (`ST_INTERSECTS`, `ST_CONTAINS`, `ST_WITHIN`, or `ST_DWITHIN` with a distance). Optionally add a WHERE clause and a row limit. The dialog builds server-side SQL (transforming to WGS84 for GEOGRAPHY/H3, or the column SRID for GEOMETRY). Large filter geometries may be simplified after confirmation so the WKT fits Snowflake’s SQL size limit; boundary matches can then be approximate. The SQL preview elides oversized WKT. On OK the plugin loads the SQL as a Snowflake query layer in the background, reports progress and cancel/empty/failure in the message bar, and zooms to the new layer.

The same filter is available as **Processing Toolbox → Snowflake → Extract Snowflake table by location** for models and batch runs (output is a local feature sink).

## Attribute-only tables
Tables without a GEOGRAPHY/GEOMETRY/H3 column appear under **Tables (no geometry)** in the Browser. Double-click one to open it as a read-only Snowflake attribute layer (attribute table and filters).

## SQL query layer
Use the toolbar **Execute SQL…** or Browser **Execute SQL…** to run a SELECT and add the result as a layer. Opening **Execute SQL…** from a Browser **table** node prefills `SELECT * FROM "schema"."table"`. The layer URI stores `connection_name` and `sql_query` (no secrets), so saving the QGIS project keeps the query and reloads it when the project opens—share the project with others who have the same named connection configured.

Layer **Filter / Query Builder** expressions are stored in the URI as a `filter=` token and restored when you reopen a saved project.

## Reload and Cortex
- **Reload from Snowflake** — refresh selected Snowflake layers (`reloadData()`).
- **Ask Snowflake (Cortex)…** — natural-language question to a read-only SELECT via `AI_COMPLETE` (needs Cortex text-model access; default `llama3.1-70b`). Review the SQL in the editor before loading as a layer.
- **Map brief (Cortex)…** — four-section brief of the current map view via a multimodal Cortex model (default `claude-3-5-sonnet`). The canvas PNG is sent as binary `TO_FILE` input (no stage required). You can ask follow-ups on the same capture, insert into a print layout label, or append to project notes.
- Model dropdowns in both dialogs are filled from `SHOW CORTEX BASE MODELS` for the connected role (with a static fallback if discovery fails).


## Mine grids and site imagery (optional)
Enable **Plugins → Snowflake → Enable mine grids (local grid)** to show the Mine grids section in the connection dialog (map a GEOMETRY SRID such as 0 to an engineering CRS), the **Snowflake Agent…** dock, large-table window/bins/cache options, and a Browser **Imagery** node for local/COG, ArcGIS, or Snowflake-stage underlays. Menu actions add bundled over/under-drill, roads, equipment and topo styles, a one-PDF-per-blast atlas export, and a Drill and Blast project template (see `doc/mine-map-templates.md`). Shared layer styles and projects can live in Snowflake: choose a schema under **Sharing setup**, then use **Save to Snowflake... / Load shared style...** in the style dialog and **Project → Open From / Save To → Snowflake** (setup SQL in `doc/mine-maps-sharing-setup.sql`, design notes in `doc/mine-maps-sharing-spike.md`, web options in `doc/mine-maps-web-options.md`). See `doc/manual-qa-runbook.md` (Mine maps) and `doc/imagery-stage-setup.sql`.

## Query telemetry (QUERY_TAG)
Every plugin SQL statement and Cortex `AI_COMPLETE` call sets a structured Snowflake session `QUERY_TAG` (JSON). Tags appear on rows in `QUERY_HISTORY` / `ACCOUNT_USAGE.QUERY_HISTORY` so you can attribute warehouse time by operation, layer, and model—without a custom audit table.

Example (current session):

```sql
SELECT query_id, start_time, query_type,
       TRY_PARSE_JSON(query_tag):op::string AS op,
       TRY_PARSE_JSON(query_tag):model::string AS model,
       TRY_PARSE_JSON(query_tag):layer::string AS layer,
       total_elapsed_time, rows_produced
FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY())
WHERE TRY_PARSE_JSON(query_tag):app::string = 'qgis-snowflake-connector'
ORDER BY start_time DESC;
```

Use `TRY_PARSE_JSON` (not `PARSE_JSON`) so rows tagged by other tools with non-JSON `QUERY_TAG` values do not abort the scan.

For longer retention across the account, use `SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY` (latency of up to ~45 minutes). Tag fields include `app`, `ver` (plugin version), `op`, `kind` (`sql` | `cortex` | `ddl` | `dml`), and optionally `conn`, `layer`, and `model`.

## Support
If you found bugs or have suggestions for improving the plugin, please [submit](https://github.com/snowflakedb/qgis-snowflake-connector/issues) the issue or contribute by creating a pull request.

Snowflake Documentation is available at:
https://docs.snowflake.com/
