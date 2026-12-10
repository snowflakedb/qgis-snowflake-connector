# Data Providers -- Provider Hierarchy, Fields, Features, H3

## Provider Hierarchy

```
SFVectorDataProvider          (base, handles fields, URI parsing, capabilities)
  |
  +-- SFGeoVectorDataProvider (GEOGRAPHY / GEOMETRY columns)
  |     - wkbType from geometry_type mapping
  |     - extent via ST_XMIN/ST_YMIN/ST_XMAX/ST_YMAX envelope
  |
  +-- SFH3VectorDataProvider  (NUMBER / TEXT H3 columns)
        - validates H3 via H3_IS_VALID_CELL (once at load)
        - wkbType always Polygon
        - extent via H3_CELL_TO_POINT centroids
```

Factory: `SFVectorDataProvider.createProvider(uri, options, flags)` reads `_geo_column_type` from the parsed URI and returns the correct subclass. Empty / unknown `geo_column_type` keeps the base provider for attribute-only tables (#105).

Provider key: `"snowflakedb"`

## Map-extent loading (`extent_mode=1`)

When the URI includes `extent_mode=1`:

- Provider skips the whole-table row-count probe (`_is_limited_unordered` stays False).
- Feature iterator never writes the shared `_features` cache.
- Each request with a filter rectangle pushes `ST_INTERSECTS` and applies `LIMIT` (not `SAMPLE`).
- Last-result cache on the provider (`_extent_cache_key` / `_extent_cache_features`) reuses an identical rectangle + filter for repaints; `reloadData()` clears it.

## Download with spatial filter

Browser action **Download with spatial filter…** (`SFDataItem`) opens `SFSpatialFilterDialog`. Extent sources: current canvas, another vector layer’s extent, or `QgsMapToolExtent` draw. SQL uses `ST_INTERSECTS` with `TO_GEOGRAPHY` (GEOGRAPHY/H3 via `H3_CELL_TO_BOUNDARY`) or `ST_GEOMETRYFROMWKT` + SRID (GEOMETRY). Accepted SQL is loaded via `SFConvertSQLQueryToLayerTask` (URI `sql_query=…`). After successful Browser/filter/convert adds, `helpers/map_zoom.py` zooms the canvas to the layer extent with a ~1.1 buffer.

## Attribute-only layers

URI with empty `geom_column` / `geo_column_type`:

- `wkbType()` → `NoGeometry`
- Iterator skips geometry-type predicates, spatial filters, and `ST_ASWKB`
- Base `featureCount()` uses cheap row count / `COUNT(*)`
- `extent()` returns an empty rectangle

## Fields

`fields()` method queries `INFORMATION_SCHEMA.COLUMNS`:

```sql
SELECT column_name, data_type
FROM information_schema.columns
WHERE table_name ILIKE '{table}'
  AND table_schema ILIKE '{schema}'   -- added for correctness
  AND data_type NOT IN ('GEOMETRY', 'GEOGRAPHY')
ORDER BY column_name, data_type
```

Maps Snowflake types to QgsField via `mapping_snowflake_qgis_type`. Note: for H3 layers, the geometry column (NUMBER/TEXT) IS included in fields -- it's not filtered out.

## Feature Iterator (`sf_feature_iterator.py`)

### Query Construction

For GEOGRAPHY/GEOMETRY the filters and any `SAMPLE`/`LIMIT` run on the raw rows; `ST_ASWKB` is projected on the outer query so it only evaluates the rows returned:
```sql
SELECT {field_cols}, ST_ASWKB(sfgeomrawauto)
FROM (
  SELECT * FROM (
    SELECT {field_cols}, {geom} AS sfgeomrawauto
    FROM {table} WHERE ST_DIMENSION({geom}) = <0|1|2> [AND viewport / subset filters]
  ) SAMPLE (N ROWS)   -- or LIMIT N, only for limited / map-extent layers
)
```
The layer type filter is `ST_DIMENSION` (shared with COUNT/extent via `_geometry_type_filter()`); GeometryCollections that pass it are skipped client side in `fetchFeature`.

For H3 (NUMBER/TEXT):
```sql
SELECT {field_cols}, ST_ASWKB(H3_CELL_TO_BOUNDARY(sfgeomrawauto)), sfgeomrawauto|H3_INT_TO_STRING(sfgeomrawauto)
FROM (SELECT {field_cols}, {geom} AS sfgeomrawauto FROM {table} WHERE {geom} IS NOT NULL)   -- after load-time H3_IS_VALID_CELL probe
```

`index_geom_column = len(field_columns)` points to the first geometry column in the result.

Map-extent H3 filters prefer ``H3_COVERAGE`` / ``H3_COVERAGE_STRINGS`` +
``ARRAY_CONTAINS`` when the viewport is small enough for the cached resolution;
otherwise they fall back to ``ST_INTERSECTS(H3_CELL_TO_BOUNDARY(...), ...)``.
Extent uses ``H3_CELL_TO_POINT`` centroids (not four boundary aggregates).

### Geometry Conversion

For GEOGRAPHY/GEOMETRY: `geometry.fromWkb(result[index_geom_column])`

For H3: Snowflake returns boundary WKB via ``ST_ASWKB(H3_CELL_TO_BOUNDARY(col))``.
The provider uses the same ``geometry.fromWkb(...)`` path — there is **no**
Python ``h3`` package and no local ``h3.cell_to_boundary``.

### Attribute Setting

The skip condition determines whether the geometry column's value is set as an attribute:

```python
if (
    field_name == self._provider._column_geom
    and self._provider._geo_column_type not in ("NUMBER", "TEXT")
):
    continue  # skip for GEOGRAPHY/GEOMETRY (binary, not useful as attr)
```

For H3 layers (NUMBER/TEXT), the geometry column value IS preserved as an attribute so it can be used during export.

### Row Limits

Defined in `helpers/limits.py`:
- `DEFAULT_ROW_LIMIT = 50,000` (GEOGRAPHY/GEOMETRY)
- `H3_ROW_LIMIT = 500,000` (NUMBER/TEXT/H3GEO)

Applied when `_is_limited_unordered` is True (table exceeds limit threshold).

## Primary Key Selection

When a layer is loaded from the browser, the user is prompted to select a primary key column (`prompt_and_get_primary_key` in `helpers/utils.py`). The flow:

1. Show combo box with all non-geometry columns from `INFORMATION_SCHEMA.COLUMNS`
2. On selection, run `check_column_has_duplicates()` (`helpers/data_base.py`) which executes `SELECT COUNT(*) - COUNT(DISTINCT "col") FROM table`
3. If duplicates exist, show a warning dialog letting the user choose to proceed or skip
4. H3 layers (data_type `"H3GEO"` or `"H3"`) skip PK selection entirely

Feature IDs are the 0-based fetch order, so no synthetic row number is selected when there is no valid PK (editing is unavailable without one).

## Capabilities

H3 and custom SQL layers are read-only. Editing (AddFeatures, ChangeGeometries, etc.) requires:
- `geo_column_type` in `("GEOGRAPHY", "GEOMETRY")`
- Non-empty `primary_key`
- No custom `sql_query`

## reloadData()

Resets: `_features=[]`, `_features_loaded=False`, `_feature_count=None`, `_extent=None`, `_fields=None`, then calls `connect_database()` for fresh connection. Called on refresh and project reopen.

## Feature ids and edits

Feature ids are positions in the provider's fid-indexed cache (`_features`); `changeGeometryValues`, `changeAttributeValues` and `deleteFeatures` resolve a fid to the primary key through it. To keep one numbering, on an edit-capable layer (`ChangeAttributeValues` capability: primary key, not row-capped, not map-extent) a filtered request (filter rect, expression, subset of attributes, no geometry) first loads the full cache and is then served from it (`_should_preload_feature_cache` in `sf_feature_iterator.py`). A filtered SQL query would otherwise number its rows 0..n and a selection made from it would hit the wrong row on edit. `addFeatures` stamps inserted features with their position in the reloaded cache (`_stamp_inserted_feature_ids`), never with the primary key value. `_unwrap_value` converts `QDate`/`QDateTime`/`QTime` to Python `date`/`datetime`/`time` before binding. Geometry edits convert the bound WKT with `TO_GEOGRAPHY(TO_VARCHAR(v.g))` / `TO_GEOMETRY(TO_VARCHAR(v.g))`.
