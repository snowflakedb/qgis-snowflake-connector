# Sharing -- Styles and Projects in Snowflake (mine grids)

Code: `local_grid/sharing/`. Everything is inert unless **Mine grids** is on (`crs_resolver.is_enabled()`). Background and probe results: `doc/mine-maps-sharing-spike.md`; SQL and grants: `doc/mine-maps-sharing-setup.sql`.

## Modules

| File | Role |
|---|---|
| `location.py`, `style_store.py`, `project_store.py` | Pure logic: location parsing, SQL builders, QML validation, project sanitizing, stores over an injected `execute(sql)` / stage. No QGIS or Snowflake imports. |
| `service.py` | Glue to the plugin's connections: settings (`connections/<name>/sharing`), `make_execute`, store factories. Imports `snowflake.connector`, so tests stub it. |
| `style_hooks.py` | Bodies of the `SFMetadataProvider` style overrides (`saveStyle`, `loadStoredStyle`, ...). Never raise into QGIS. |
| `project_storage.py` | Python `QgsProjectStorage` + GUI provider for `snowflake://` (Open From / Save To), and `upload_project`. |
| `load_tracker.py` | `ProjectLoadTracker`: `loading` is true between QGIS reading a project's layers and the end of the read. |
| `ui.py` | Dialogs and `apply_default_styles`. |

## Rules to keep

- Styles: `listStyles` cannot be overridden from Python (the lists arrive empty in C++), so picking a style uses the plugin's **Load shared style...** dialog.
- QML from the shared table is validated before it is applied (no actions, init code, embedded widgets, map tips or virtual/expression fields).
- Default-style autoload is opt-in per connection and skipped while a project loads (`ProjectLoadTracker`), because a saved project carries its own styles. Interactive adds in a saved project still get it.
- Projects are sanitized on upload (`authcfg=` becomes `connection_name=`, secrets refuse the upload) and never overwritten silently.
- **Share project template...** can upload the open project as last saved (the file on disk, unsaved edits are not included), the bundled template, or a `.qgz`/`.qgs`; the open project is never repointed.

## Tests

`test/test_mine_sharing.py`: pure tests run anywhere; the QGIS-gated class loads the plugin as package `sfplug` with `service`, `helpers.utils` and the data provider stubbed (`_load_plugin_package`).
