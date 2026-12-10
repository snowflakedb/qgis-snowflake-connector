# Proposal: ship Snowflake Connector as a recommended / bundled QGIS plugin

This document is the outreach brief for QGIS packagers (OSGeo4W, macOS
bundle maintainers, and Linux distributions). It is not a formal QEP; it is
what Snowflake maintainers should send when asking packagers to include the
plugin and its Python dependency.

## Ask

1. **Bundle or recommend** the stable plugin
   [Snowflake Connector for QGIS](https://plugins.qgis.org/plugins/qgis-snowflake-connector/)
   (folder name `qgis-snowflake-connector`).
2. **Ship `snowflake-connector-python` ≥ 4.7.2** in the same Python environment
   QGIS uses, together with a compatible **`cryptography` + `pyOpenSSL`** pair
   (always upgrade those two together).
3. Optionally set plugin setting `show_cortex_tools=false` for leaner default
   UIs; Cortex Ask / Map brief remain available when left at the default
   (`true`).

Without (2), users still hit a stub plugin and a Log Messages install hint.
That is acceptable for a community plugin, but not for a default-grade
feature.

## Why

- The plugin is **already approved and stable** on plugins.qgis.org (latest
  stable 1.1.1; regular releases since late 2024).
- QGIS version range in metadata: **3.34.1–4.99** (Qt6 / QGIS 4 covered).
- CI runs pure-Python tests on Ubuntu, Windows, and macOS, plus QGIS Docker
  jobs for LTR and latest images (see `.github/workflows/ci.yml`).
- Dependency policy is **packager-first**: the plugin does **not** auto-`pip`
  install (removed after macOS UI freezes, issue #114). It only checks for a
  minimum version and shows a clear message.
- Support owner: Snowflake Inc. (GitHub issues on
  https://github.com/snowflakedb/qgis-snowflake-connector).
- Security: plugin-repository Bandit / scan annotations are maintained in
  recent releases; see changelog in `metadata.txt`.

## What to package

| Component | Notes |
| --- | --- |
| Plugin ZIP / files | Built with `python scripts/build_package.py` → single top-level folder `qgis-snowflake-connector` |
| `snowflake-connector-python` | Pin `>=4.7.2` (see `MIN_SNOWFLAKE_CONNECTOR_VERSION` in `helpers/utils.py`) |
| `cryptography` + `pyOpenSSL` | Must resolve as a pair; mismatched pairs cause SSL import failures at plugin load |
| Optional | Hide Cortex toolbar actions via `show_cortex_tools=false` |

Do **not** redistribute GitHub “Source code (zip)” archives; they use a
versioned root and create a second plugin install.

## Channels

### OSGeo4W (Windows)

- Add / update a package that installs the plugin under the QGIS plugins path
  and the Python wheels into the OSGeo4W Python site-packages used by QGIS.
- Document the package name in the QGIS Windows installer “recommended
  plugins” or optional packages list if that mechanism is available.
- Contact: OSGeo4W maintainers / QGIS Windows packaging list.

### macOS official bundle

- Include the plugin in the app bundle’s plugin directory **or** ship it as a
  recommended post-install item.
- Ensure the bundled Python framework contains `snowflake-connector-python`
  (and the cryptography / pyOpenSSL pair) so Gatekeeper / SIP users never need
  a manual pip into the framework.
- Contact: QGIS macOS packaging maintainers.

### Linux distributions

- Distro packages (`qgis`, `python3-qgis`) vary. Prefer a separate package
  such as `qgis-plugin-snowflake` that depends on
  `python3-snowflake-connector-python` (or the distro’s equivalent).
- For Ubuntu/Debian and Fedora, open packaging bugs with this document linked.
- Flatpak / AppImage: add the dependency inside the runtime or document that
  Snowflake support needs the host plugin + connector package.

## Evidence packagers usually ask for

- Plugin listing: https://plugins.qgis.org/plugins/qgis-snowflake-connector/
- Source / issues: https://github.com/snowflakedb/qgis-snowflake-connector
- User-facing draft: [`doc/qgis-user-manual-snowflake.md`](qgis-user-manual-snowflake.md)
- Troubleshooting: [`skill/troubleshooting.md`](../skill/troubleshooting.md)
- Telemetry disclosure: every SQL / Cortex call sets a JSON Snowflake
  `QUERY_TAG` (documented in the user-manual draft). No custom audit table;
  tags appear in Snowflake `QUERY_HISTORY`.

## Adoption figures (caution)

The plugins.qgis.org version table shows a numeric column per release that is
**not labelled** on the public page. Do **not** quote those numbers as
downloads in outreach until the column meaning is confirmed with the plugin
repo maintainers (downloads vs installs vs another metric).

## Maintainer commitments

Snowflake maintainers commit to:

1. Keep the plugin stable (`experimental=False`) and release regularly.
2. Keep CI green on the supported QGIS range.
3. Triage GitHub issues and coordinate dependency pin bumps with packagers.
4. Document `QUERY_TAG` behaviour for privacy / ops reviewers.

## Fallback if packagers decline

If bundling is refused, keep the current check-only UX and reconsider an
opt-in background install into a **plugin-private** directory (not user
site-packages). That path is out of scope until packagers respond.

## Suggested first message (short)

> We maintain the stable Snowflake Connector for QGIS plugin and would like it
> considered as a recommended/bundled plugin. The blocker for a default-grade
> experience is shipping `snowflake-connector-python>=4.7.2` (with a matching
> cryptography/pyOpenSSL pair) in the QGIS Python environment—the plugin no
> longer auto-installs via pip. Happy to help with recipes and version pins.
> Details: [link to this document].
