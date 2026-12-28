# Mine maps: web viewing options (P5, document only)

No code ships for this. It records two ways to show the same Cartesian (SRID 0 /
local grid) mine data on the web, with constraints and a recommendation. Both
assume there is **no web basemap**: a mine grid is not georeferenced, so the
usual tile basemaps cannot line up with it.

## Option A: Streamlit in Snowflake + deck.gl `OrthographicView`

Data stays in Snowflake; the app runs next to it under the viewer's role.

- Render with deck.gl (via `st.pydeck_chart` / pydeck) using an
  `OrthographicView`, not `MapView`. Coordinates are plotted as plain X/Y, which
  matches SRID 0 without any projection.
- Layers: `ScatterplotLayer` (drill holes, equipment), `PathLayer` (roads,
  contours), `PolygonLayer` (blasts, pits). Imagery can be a `BitmapLayer` with
  explicit bounds in grid units, once the image is exported to a PNG/JPEG with
  known corner coordinates (COGs are not read directly).
- Styling is re-implemented in the app (colour scales for over/under-drill,
  categories for roads and equipment). The bundled QGIS QML is not reused.
- Large tables: query with the same patterns the plugin uses (time window,
  server-side bins) and cap rows returned to the browser.
- Auth and access: inherited from Snowflake (RBAC, row access policies); no
  extra service to secure.
- Constraints to verify on your account: which Streamlit/pydeck versions and
  view types are supported in Streamlit in Snowflake, and payload size limits.
- Fit: fast to build, good for read-only dashboards. Not a replacement for
  cartographic output (no atlas PDFs, no layout).

## Option B: QGIS Server on Snowpark Container Services (SPCS)

Serve the same `.qgz` the engineers edit in QGIS (WMS/WFS, and print layouts
as PDF).

- Run a QGIS Server container as an SPCS service with a public endpoint; users
  sign in through Snowflake's endpoint authentication.
- The project file comes from the shared project stage (see
  `mine-maps-sharing-setup.sql`); the plugin's hygiene rules (no secrets,
  connection referenced by name) apply.
- Data access is the hard part. The project's layers use this plugin's Python
  `snowflakedb` provider, which QGIS Server only loads if the plugin is
  installed as a server-side Python plugin and a connection is configured for
  the service role. Alternatives: refresh GeoPackage snapshots from Snowflake on
  a schedule and point a server copy of the project at them; this loses live
  data but is simpler to operate.
- CRS: the project uses the engineering CRS from the mine-grid setup. WMS
  clients must support a custom CRS; a plain web map (Leaflet/OpenLayers) can
  use a simple CRS with no reprojection.
- Output: identical symbology and layouts, including the blast atlas PDFs.
- Cost and operations: a container pool to size, patch and monitor.

## Constraints common to both

- No basemap; imagery is the only background and must be in the same grid.
- The grid CRS definition must be shared with every client (a name and a
  `PROJ`/WKT string), because EPSG codes do not describe it.
- Data stays under Snowflake grants; avoid copying it into a separate store
  unless snapshots are acceptable.

## Recommendation

Start with **Option A** for a read-only viewer: it needs no new infrastructure
and keeps access inside Snowflake. Add **Option B** only if customers need the
exact QGIS cartography on the web (print layouts, shared symbology). When doing
so, prefer scheduled GeoPackage snapshots first and live Snowflake access from
the server later.
