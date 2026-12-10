# Mine maps batch 5: sharing spike findings

Question: can a plugin share layer styles and projects through Snowflake using
QGIS' own hooks (Python `QgsProviderMetadata` style methods and a Python
`QgsProjectStorage`), or does it need plain menu actions?

Method: ran probes inside a live QGIS with the installed `snowflakedb`
provider metadata and throwaway Python classes (nothing persisted).

## Results (QGIS 3.44.8, macOS)

| Hook | Result | Notes |
|---|---|---|
| `saveStyle` override | Yes | Called by `QgsVectorLayer.saveStyleToDatabase` with the uri, QML, SLD, name, description and default flag. `errCause` cannot be returned from Python, so the plugin shows its own message. |
| `getStyleById` override | Yes | Return value reaches `getStyleFromDatabase`. |
| `styleExists` override | Yes | Returns `(bool, error)`. |
| `loadStyle` / `loadStoredStyle` override | Partly | Return shapes are `str` and `(qml, name, error)`. Called directly they work. Not reached from `loadNamedStyle` / `loadDefaultStyle` on an *invalid* layer (no live connection in the probe), so the default-style auto-load is verified manually (runbook). |
| `listStyles` override | **No** | A Python override cannot return the id/name/description lists: mutating the lists in place or returning a tuple both arrive empty in C++. QGIS' own "Load from database" picker would stay empty, so `listStyles` is not overridden. |
| `QgsDataProvider.styleStorageCapabilities` | Yes (3.34+) | Advertise `SaveToDatabase` only. |
| Python `QgsProjectStorage` | Yes | `QgsProject.write("scheme://...")` and `read(...)` call `writeProject` / `readProject` with a device holding a `.qgz` (zip) payload. |
| `QgsGui.projectStorageGuiRegistry().registerProjectStorage` | Yes | Adds the entry to **Project > Open From** and **Save To** at runtime (the menus are rebuilt on show), and unregistering removes it. |
| Project load vs interactive add | Yes | While a project is read, `loadingLayer` fires before `layersAdded` and `readProject` after; an interactive add emits only `layersAdded` (probed on a separate `QgsProject`, QGIS 3.44). The default-style autoload uses this instead of `fileName()`. |
| Threading | Main thread | All probes ran on the GUI thread. |

QGIS 3.34 and 4.x were not available for the probe. The APIs used exist in
3.34 (`styleStorageCapabilities` is 3.34+); the Qt6 enum spellings follow the
rest of the plugin (`Qgis.ProviderStyleStorageCapability`). Re-run the batch 5
runbook on 3.34 and 4.x before release.

## Decision

Hybrid, as confirmed:

- Projects: native **Open From / Save To > Snowflake** (storage + GUI provider),
  plus **Share project template...** for uploading the bundled template or a
  `.qgz` file.
- Styles: native **Save to database** (`saveStyle`) writes the shared table;
  picking a style uses the plugin's **Load shared style...** dialog because
  `listStyles` cannot be implemented from Python. The optional per-table default
  is applied by the plugin on layer add (opt-in) rather than by QGIS.

The data model (table, stage, catalog) is the same either way.
