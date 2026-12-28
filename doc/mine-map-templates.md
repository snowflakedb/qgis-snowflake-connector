# Mine map styles, blast atlas and templates (batch 4)

Available only while **Plugins → Snowflake → Enable mine grids (local grid)** is on. All items live in the same Snowflake menu.

## Bundled styles — *Apply mine-map style…*

Pick a vector layer, a style, the value field and (over/under-drill only) the tolerance.

| Style | Geometry | Default field | Notes |
|---|---|---|---|
| Over / under-drill | point | `DEVIATION` | Diverging ramp (RdBu); values within ±tolerance are neutral grey. Negative = under-drill, positive = over-drill when `DEVIATION = ACTUAL_DEPTH - DESIGN_DEPTH`. Default tolerance ±1.0 grid unit. |
| Roads by class | line | `CLASS` | HAUL, RAMP, ACCESS, SERVICE, other. Use `STATUS` by naming it as the field. |
| Equipment by type | point | `TYPE` | TRUCK, SHOVEL, DRILL, DOZER, GRADER (distinct marker shapes), other. |
| Topo contours | line | `ELEVATION` | Thin contour lines with the elevation label along the line. |

The QML files in `local_grid/styles/` are the visual source of truth. If you keep the default field and tolerance the QML is loaded unchanged; any other tolerance or field rewrites the renderer through the validated style vocabulary (no hand-edited XML). Choosing another field for a categorized style regenerates the categories from the layer's values.

Agent results: when a `map_spec` asks for a diverging scale and includes a numeric `tolerance`, it is passed through to the same neutral-band renderer.

## Blast atlas — *Export blast atlas PDF…*

1. Set the project CRS to the mine grid first (units for the scale bar are read from the project CRS, never hard-coded).
2. Choose the blast polygon layer, the blast id field (default `BLAST_ID`) and an output folder. Optionally list blast ids (comma separated) to export only those.
3. The plugin adds (or updates) a **Drill and Blast atlas** layout from `local_grid/layouts/drill_and_blast_atlas.qpt` and writes one PDF per blast: `blast_<id>.pdf` (unsafe filename characters become `_`).

The layout has a title, a blast-id label driven by the atlas, the map, a legend, a scale bar and an imagery/print-date label. The imagery label lists the visible layers of the project's **Imagery** group. You can open and edit the layout in the Layout Manager; re-running the export keeps your edits to the layout items and refreshes only the atlas settings, scale-bar units and imagery label.

The export runs on the main thread (QGIS layout rendering is not thread-safe), so QGIS is busy while large atlases render.

## Templates — *New mine map from template…*

- `local_grid/templates/drill_and_blast.qgz`: empty **Imagery** group, **Drill and Blast** group (blast polygons, drill holes) and **Site context** group (equipment, roads, topo contours), plus the atlas layout.
- `drill_and_blast.qlr` and `site_context.qlr`: the same two groups as layer definition files (Layer → Add from Layer Definition File…).

The layers are empty placeholders (memory layers with the expected field names). To use real data:

1. Set the project CRS to your mine grid (Project → Properties → CRS).
2. For each placeholder, right-click → **Change Data Source…** and pick the table from your Snowflake connection (or drag the table from the Browser and copy the style: right-click → Styles → Copy Style / Paste Style).
3. Add imagery from the Browser's **Imagery** node into the **Imagery** group.

The menu action asks for a new `.qgz` path, copies the template there (it refuses to overwrite an existing file), prompts to save the current project, and opens the copy.

Regenerate all bundled assets (maintainers) from the repository root with a QGIS Python: `python scripts/build_mine_assets.py`.

Out of scope here: Snowflake-backed project storage and shared style tables (batch 5).
