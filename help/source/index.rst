.. QGISSnowflakeConnector documentation master file, created by
   sphinx-quickstart on Sun Feb 12 17:11:03 2012.
   You can adapt this file completely to your liking, but it should at least
   contain the root `toctree` directive.

Welcome to QGISSnowflakeConnector's documentation!
============================================

Contents:

.. toctree::
   :maxdepth: 2

Requirements
============

* QGIS **3.34.1–4.99** (including QGIS 4 / Qt6).
* Python package ``snowflake-connector-python`` **≥ 4.7.2** in the same
  interpreter QGIS uses, plus a matching ``cryptography`` / ``pyOpenSSL``
  pair (upgrade those two together).
* If the connector is missing or too old, the plugin loads as a no-op stub
  and writes install steps to **Log Messages → Snowflake Plugin**. See the
  project README and ``skill/troubleshooting.md``.
* Ask Snowflake / Map brief (Cortex) are experimental. Hide them from the
  toolbar and menu with plugin setting ``show_cortex_tools=false`` under the
  Snowflake / ``SF_QGIS_PLUGIN`` settings group (default remains visible).

Large tables and oversized spatial workflows
=======================================

When a Snowflake spatial table exceeds the plugin row cap, QGIS prompts for how
to load it:

* **Load sample of visible extent** (default) — random ``SAMPLE`` of rows that
  ``ST_INTERSECTS`` the current map view. Panning or zooming re-samples the new
  view. If no canvas extent is available, the plugin falls back to a whole-table
  sample.
* **Load with live map-extent loading** — each map render fetches only the
  visible rectangle with a per-request row ``LIMIT`` (URI ``extent_mode=1``).
  Also available from the Browser (**Add with map-extent loading**) and the
  Snowflake toolbar toggle.
* **Load all rows** — loads the full table (slow / memory-intensive).
* **Cancel** — aborts the add.

Oversized H3 tables enable map-extent loading automatically. For dense areas of
interest, prefer live map-extent loading and consider
``ADD SEARCH OPTIMIZATION ON GEO(<geom_column>)`` on the Snowflake table.

Layer filters (definition queries) set via QGIS Filter / Query Builder are
stored in the layer URI as a ``filter=`` token and restored when you reopen a
saved project.

Execute SQL from a Browser table
================================

Choosing **Execute SQL…** on a table node prefills
``SELECT * FROM "schema"."table"`` (quoted identifiers) in the editor.

Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
