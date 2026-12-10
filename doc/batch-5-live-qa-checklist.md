# Batch 5 live QA checklist (handover)

You run these. Paste any Snowflake error text, QGIS version and screenshots of failures back so the SQL / hooks can be fixed. Full steps: [`manual-qa-runbook.md`](manual-qa-runbook.md) (Mine maps batch 5). Spike context: [`mine-maps-sharing-spike.md`](mine-maps-sharing-spike.md).

## 1. Live Snowflake (trial account + second read-only role)

Run runbook items 1–11. Watch these especially:

| Check | Where | Expected | Paste back on failure |
|---|---|---|---|
| Sharing setup DDL | Sharing setup → Create objects | `QGIS_LAYER_STYLES`, stage `QGIS_PROJECTS`, `QGIS_PROJECT_CATALOG` exist | Full Snowflake error |
| Style MERGE upsert | Save to Snowflake (default + non-default) | One row per name; default moves; `OWNER` is you | SQL text + error |
| Style load (viewer) | Second role: Load shared style | Lists styles; Apply works; Save fails clearly | Error on save |
| Project MERGE upsert | Project → Save To → Snowflake | Stage file + catalog row; reopen on other machine | Error from `write` / catalog |
| Stale-write token | Save after someone else saved | Prompt shows author + time; No keeps theirs | Prompt text / wrong overwrite |
| `PUT` / `GET` | Project save/open | Round-trip works | PUT/GET SQL + error |
| Windows `file://` | Same on a Windows QGIS if available | PUT/GET with a Windows path | Path used + error |
| `fetchall` on PUT/GET | same | No Python traceback after PUT/GET | Traceback |
| Secrets refuse | Project with password / pre-signed URL | Upload refused with setting names | Message text |
| Share open project | Share project template… with a saved local project | Open project option selected; upload does not repoint the project | Dialog state |

## 2. QGIS 3.34 and 4.x

On each version, run runbook items 1–10 and record:

| Probe | 3.34 | 4.x | Notes |
|---|---|---|---|
| Mine grids on: sharing menus + Open From / Save To > Snowflake | | | |
| `Qgis.ProviderStyleStorageCapability.SaveToDatabase` (no crash) | | | |
| Save as Default → Database appears on a Snowflake layer | | | |
| Load shared style dialog works | | | |
| Default autoload: project load keeps styles; interactive add applies | | | |
| Qt6 enum spellings / other crashes | | | |

Update [`mine-maps-sharing-spike.md`](mine-maps-sharing-spike.md) once results are in (or send results and ask for the doc update).

## 3. Valid-layer style hooks (live Snowflake layer)

Spike only tested an invalid layer. With a real table layer, a saved shared default, and autoload on:

1. Add the table from the browser / Data Source Manager.
2. Confirm the default style is applied (plugin path or QGIS hook).
3. Layer Properties → Style → Save as Default → Database: option is present and writes to `QGIS_LAYER_STYLES`.
4. Optional: temporarily disable the plugin's `apply_default_styles` path (or use a debugger) and check whether QGIS alone calls `loadStoredStyle` / `loadStyle` on add.

If QGIS never calls those hooks on a valid layer, say so; they can be dropped in favour of the plugin layer-added path only.

## 4. Decisions still yours

- Keep PR #140 as one PR, or split (batch 1 CRS / batches 2–4 / batch 5) if review stalls.
- Roadmap (atlas polish, agent streaming, agent-calls-QGIS, imagery swipe): wait for partner answers; nothing to build yet.
