# Working with Snowflake (draft for docs.qgis.org)

> Draft user-manual page for the QGIS User Guide. Convert to reStructuredText
> when submitting upstream. Source of truth for install and feature behaviour
> also lives in the project [README](../README.md).

## Overview

The **Snowflake Connector for QGIS** lets QGIS connect to Snowflake and load
GEOGRAPHY, GEOMETRY, and H3 spatial tables (and attribute-only tables) as
layers. It is a stable plugin on
[plugins.qgis.org](https://plugins.qgis.org/plugins/qgis-snowflake-connector/)
and requires QGIS 3.34.1 or later (including QGIS 4 / Qt6).

## Requirements

- QGIS **3.34.1–4.99**
- Python package **`snowflake-connector-python` ≥ 4.7.2** in the same
  interpreter QGIS uses
- Matching **`cryptography`** and **`pyOpenSSL`** pair (upgrade them together;
  never upgrade `cryptography` alone)

If the connector is missing or too old, the plugin loads as a no-op stub and
writes install steps to **Log Messages → Snowflake Plugin**. Using QGIS’s own
interpreter (on Windows, the OSGeo4W Shell):

```bash
python -m pip install --upgrade \
  "snowflake-connector-python>=4.7.2" cryptography pyopenssl
```

Then restart QGIS. See
[skill/troubleshooting.md](../skill/troubleshooting.md) for SSL mismatch and
site-packages shadowing issues.

Packagers who ship QGIS with this plugin should bundle the dependency so users
do not need a manual `pip` step.

## Installation

1. **Plugins → Manage and Install Plugins → All**
2. Search for **Snowflake Connector for QGIS**
3. Click **Install Plugin**

Alternatively, download **`qgis-snowflake-connector.zip`** from the project
[Releases](https://github.com/snowflakedb/qgis-snowflake-connector/releases)
page and use **Plugins → Install from ZIP**. Do not use GitHub’s “Source code
(zip)” archive; that uses a versioned root folder and can install a second
copy of the plugin.

After upgrading, fully restart QGIS so the vector data provider reloads.

## Connect

1. **Layer → Data Source Manager → Snowflake**
2. Create a connection and enter account locator, warehouse, database, and
   credentials
3. Choose connection type: **Default Authentication** or **SSO**

Azure accounts may use a locator of the form `locator.region.azure`
(for example `snowflake.west-europe.azure`).

Named connections are stored in the QGIS profile (no secrets in layer URIs when
using the authentication manager / `authcfg`).

## Load a table

In the **Browser** or Data Source Manager, open the connection, expand a
schema, and double-click a spatial table. The map zooms to the layer extent
when available.

The **Snowflake** toolbar (**Plugins → Snowflake**) provides Execute SQL,
Reload from Snowflake, map-extent toggle, and optional Cortex tools.

## Large tables (map-extent loading)

For tables too large to sample wholesale:

- Browser: right-click a spatial table → **Add with map-extent loading**
- Toolbar: **Toggle map-extent loading**

Layers with `extent_mode=1` fetch features intersecting the current map
rectangle (per-request row LIMIT). They are read-only. Warehouse cost still
depends on clustering and pruning; `ADD SEARCH OPTIMIZATION ON GEO(<column>)`
helps.

When an H3 table exceeds the H3 row cap (~500k), Browser / Data Source Manager
adds enable map-extent loading automatically.

### Oversized spatial tables

When a non-H3 spatial table exceeds the row cap, the plugin offers:

| Choice | Behaviour |
| --- | --- |
| **Load sample of visible extent** (default) | Random sample intersecting the current map view; pan/zoom re-samples |
| **Load with live map-extent loading** | Same as map-extent mode above |
| **Load all rows** | Full table (slow / memory-intensive) |
| **Cancel** | Do nothing |

## One-shot spatial filter

Browser: right-click a spatial table → **Download with spatial filter…**

Filter sources: canvas / layer envelope / drawn rectangle, layer geometry, or
selected features. Predicates: `ST_INTERSECTS`, `ST_CONTAINS`, `ST_WITHIN`,
`ST_DWITHIN`. Optional WHERE and LIMIT. The result loads as a Snowflake query
layer.

Also available as **Processing Toolbox → Snowflake → Extract Snowflake table by
location** (local feature sink).

## Attribute-only tables

Tables without GEOGRAPHY / GEOMETRY / H3 appear under **Tables (no geometry)**
in the Browser and open as read-only attribute layers.

## SQL query layers

**Execute SQL…** (toolbar or Browser) runs a SELECT and adds the result as a
layer. The URI stores `connection_name` and `sql_query` (no secrets), so saved
projects reload the query when opened. Layer filter expressions are stored as a
`filter=` URI token.

## Reload and Cortex (experimental)

- **Reload from Snowflake** — refresh selected Snowflake layers
- **Ask Snowflake (Cortex)…** — natural-language question → read-only SELECT via
  `AI_COMPLETE` (needs Cortex text-model access)
- **Map brief (Cortex)…** — multimodal brief of the current map view

Ask and Map brief are experimental. To hide them from the toolbar and menu, set
plugin setting `show_cortex_tools=false` under the Snowflake /
`SF_QGIS_PLUGIN` settings group (default remains visible).

## Query telemetry (QUERY_TAG)

Every plugin SQL statement and Cortex `AI_COMPLETE` call sets a structured
Snowflake session `QUERY_TAG` (JSON). Tags appear in `QUERY_HISTORY` /
`ACCOUNT_USAGE.QUERY_HISTORY` so warehouse time can be attributed by operation,
layer, and model.

Example:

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

Use `TRY_PARSE_JSON` (not `PARSE_JSON`) so non-JSON tags from other tools do
not abort the scan. Fields include `app`, `ver`, `op`, `kind`
(`sql` | `cortex` | `ddl` | `dml`), and optionally `conn`, `layer`, and
`model`.

## Known limits

- Map-extent layers are read-only; feature IDs are per query
- Dense views may show a truncated subset (row LIMIT)
- After plugin upgrade, restart QGIS before relying on provider behaviour
- Cortex features need Cortex model entitlements on the Snowflake role

## Support

- Issues and contributions:
  https://github.com/snowflakedb/qgis-snowflake-connector/issues
- Snowflake documentation: https://docs.snowflake.com/
