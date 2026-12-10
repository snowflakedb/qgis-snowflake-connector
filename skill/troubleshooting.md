# Troubleshooting Guide

## Plugin Won't Load

### QGIS freezes or shows "Invalid Data Source: /-m …" at startup (issue #114)

Previous versions attempted to auto-install missing Python dependencies (via `subprocess` or `pip._internal`) during plugin load on the UI thread. On macOS, the resolved `python3` inside the `.app` bundle was sometimes a launcher stub that re-executed QGIS itself, causing an infinite loop and a frozen UI. The log would show `Unable to load /-m`, `/pip`, `/install`, `/--upgrade`.

Fixed by removing all auto-install logic from `check_install_package`. The plugin now only checks for dependencies (including a minimum `snowflake-connector-python` version of **4.7.2**) and shows a clear message if they are missing or too old. Install manually with QGIS’s own interpreter (on Windows, the OSGeo4W Shell):

```bash
python -m pip install --upgrade \
  "snowflake-connector-python>=4.7.2" cryptography pyopenssl
```

Then restart QGIS.

### "No module named 'qgis-snowflake-connector.tasks.sf_connect_task'"

The installed zip is missing the `tasks/` directory. Rebuild the package ensuring all directories (`tasks`, `scripts`, `help`, etc.) are included. See packaging section in SKILL.md.

### "No root folder was found inside"

The zip has files at the top level instead of inside a root directory. The zip must contain `qgis-snowflake-connector/` as the root folder with all plugin files inside it.

### "AttributeError: module 'lib' has no attribute 'GEN_EMAIL'"

Incompatible `cryptography` / `pyOpenSSL` pair in the Python environment QGIS is using. `cryptography` 49.0.0 removed the OpenSSL CFFI bindings (`GEN_EMAIL`, `GEN_DNS`, `GEN_URI`) that older `pyOpenSSL` (<= 26.1.0) references in its `X509Extension` class body, so `import OpenSSL` raises at import time. `snowflake-connector-python` imports `OpenSSL`, so the plugin fails to load with a raw traceback that mentions QGIS/Qt paths but is unrelated to the QGIS version (QGIS 3.34.1 through 4.x are all supported).

Version boundary: `pyOpenSSL` only stopped referencing these symbols in 26.2.0. Compatible pairs are e.g. `pyOpenSSL` 26.2.0 with `cryptography` < 49, or `pyOpenSSL` >= 26.3.0 with `cryptography` >= 49.

Fix, using QGIS's own interpreter (on Windows, the OSGeo4W Shell; elsewhere, run `import sys; print(sys.executable)` in the QGIS Python console). Upgrade the pair together, never `cryptography` alone. The correct command depends on the installed `snowflake-connector-python`:

- Connector >= 4.7.2 (no upper bounds on either dependency):
```bash
python -m pip install --upgrade "snowflake-connector-python" cryptography pyopenssl
```
- Connector 4.0.0 (pins `pyOpenSSL < 26.0.0`, below the fixed version): also upgrade the connector so a modern `pyOpenSSL` is allowed, otherwise pin `cryptography` below 49:
```bash
python -m pip install --upgrade "snowflake-connector-python>=4.7.2" cryptography pyopenssl
```

Then restart QGIS. If the mismatch persists, a copy in your per-user site-packages (e.g. `%APPDATA%\Python\PythonXX\site-packages` on Windows) may be shadowing QGIS's bundled packages; the two layers can hold different versions that no resolver ever validated together. The plugin's `__init__.py` catches this and logs a diagnostic with the resolved versions and paths.

### "cannot import name 'ExtensionOID' from 'cryptography.hazmat._oid'"

Outdated `cryptography` package. Fix, using QGIS's own interpreter (on Windows, the OSGeo4W Shell): `python -m pip install --upgrade cryptography pyopenssl` — always upgrade the pair together, never `cryptography` alone. Then restart QGIS. The plugin's `__init__.py` catches this and logs a diagnostic message.

### "snowflake-connector-python is missing" / "too old"

QGIS's "Install from ZIP" does not install pip dependencies, and the plugin never installs anything automatically. When the package is missing or too old, the plugin loads as a stub:

- Click **Install dependencies** in the message bar (or **Plugins → Snowflake Connector → Install dependencies**). This runs `pip install --target` in the background into `<QGIS profile>/snowflake_connector_deps/pyX.Y` (not user site-packages), then asks you to restart QGIS. It is opt-in and uses QGIS's own interpreter, never `sys.executable` (which is the QGIS GUI binary on macOS/Windows and would relaunch QGIS, issue #114).
- Or install manually with QGIS’s own interpreter. On macOS (.app) the interpreter needs `PYTHONHOME`:
```bash
PYTHONHOME=/Applications/QGIS.app/Contents/Frameworks \
/Applications/QGIS.app/Contents/MacOS/python3.12 -m pip install --upgrade \
  "snowflake-connector-python>=4.7.2" cryptography pyopenssl
```
On Windows use the OSGeo4W Shell; elsewhere run `python -m pip install --upgrade "snowflake-connector-python>=4.7.2" cryptography pyopenssl` with QGIS's Python.

Then restart QGIS. Full diagnostics (resolved versions and paths) are written to **Log Messages → Snowflake Plugin**.

## Data Issues

### Attributes show NULL after refresh or project reopen

The `reloadData()` method must reset `_fields = None` and call `connect_database()`. Also verify the `INFORMATION_SCHEMA.COLUMNS` query includes `table_schema ILIKE` filter (without it, columns from same-named tables in different schemas can collide).

### H3 column shows NULL during export

Two possible causes:
1. **TEXT-type H3**: The feature iterator skip condition must use `not in ("NUMBER", "TEXT")` instead of `!= "NUMBER"`. Without this fix, TEXT H3 cell values are not stored as attributes.
2. **Smart export not active**: If the source layer is not detected as H3 (`is_h3_layer=False`), the export writes polygon WKB instead of the H3 cell index. Verify the source URI contains `geo_column_type=NUMBER` or `geo_column_type=TEXT`.

### H3 cell value precision loss

H3 cell indices are 64-bit unsigned integers. The provider maps NUMBER to QMetaType.Double, and the feature iterator converts via `float()`. This loses precision for large indices (float has 53-bit mantissa). The exported value may differ by 1-2 from the original. A future fix could store H3 NUMBER values as strings to preserve exact values.

### PARSE_JSON errors in VALUES clause

Snowflake does not allow function calls like `PARSE_JSON()` directly in a VALUES clause. The plugin uses `INSERT INTO ... SELECT ... FROM VALUES ... AS v(...)` and places `PARSE_JSON(v.cN)` in the SELECT projection instead.

### Primary key column has duplicates

If a user selects a column with duplicate values as the primary key, features may get duplicate IDs causing rendering glitches or editing failures. The plugin now validates uniqueness via `check_column_has_duplicates()` in `helpers/data_base.py` and warns the user before accepting. If the user proceeds anyway, the layer will load but editing may be unreliable.

### Empty geometry becomes error instead of NULL

The VALUES tuple must write `NULL` (not empty string) when `hex_string == ""`. This applies to both the first position (geometry column) and the duplicate geometry field slot.

## Connection Issues

### ResourceWarning: unclosed ssl.SSLSocket

Comes from inside `snowflake-connector-python`'s vendored urllib3. Not a plugin bug. The warning is cosmetic. Suppressing globally with `warnings.filterwarnings` is not recommended.

### Login timeout

Default `login_timeout=5` seconds. For SSO (externalbrowser), this may be too short. The dialog can pass `long_timeout` to extend it.

### Connection expired during long operations

`create_cursor()` checks `connection.expired` and auto-reconnects via `reconnect()`. But if the reconnect itself fails (e.g., credentials changed), the error propagates to the caller.

## Debugging Tips

- **QGIS Log Messages panel**: The plugin logs to tag "Snowflake Plugin". Check for WARNING and CRITICAL messages.
- **Feature iterator errors**: Attribute conversion errors are logged via `QgsMessageLog` (not `print`).
- **SQL debugging**: The generated SQL can be inspected by adding temporary logging in `execute_query()` or the algorithm's batch loop.
- **URI inspection**: Call `layer.source()` on any loaded Snowflake layer to see the full URI with all key=value pairs.
- **Test without QGIS**: Regression tests use source-file assertions and a stubbed `qgis` module. See testing section in SKILL.md.

## Browser Panel Issues

### Schemas or non-geo tables not visible

The `INFORMATION_SCHEMA.COLUMNS` query in `sf_data_item.py:get_query_metadata()` applies a `DATA_TYPE` filter. This filter must only apply when `item_type == "table"`, not for schema-level queries. Non-geo tables should be visible but not double-clickable for layer creation (guarded by `if not self.geom_column: return False`).

### Double-clicking non-geo table crashes

The `handleDoubleClick` method must check `if self.item_type == "table" and not self.geom_column: return False` before attempting layer creation.
