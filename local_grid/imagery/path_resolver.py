"""Project path writer/preprocessor for ``snowflake-imagery://`` URIs.

Saved projects store the stable URI (no secrets, no short-lived signed URLs).
On load, the preprocessor re-resolves the item to an openable GDAL/QGIS path.
"""

from __future__ import annotations

import typing

from .catalog import (
    KIND_ARCGIS,
    KIND_FILE,
    KIND_STAGE,
    arcgis_layer_source,
    file_source_path,
    parse_stable_uri,
)
from .settings import find_item, get_catalog

_REGISTERED = False
_URL_CACHE: typing.Dict[str, typing.Tuple[str, float]] = {}
_URL_TTL_SECONDS = 50 * 60  # re-sign before the typical 1 h stage expiry


def _iter_catalog_items():
    try:
        from ...helpers.utils import get_connection_child_groups
    except Exception:
        return
    for connection_name in get_connection_child_groups():
        for item in get_catalog(connection_name):
            yield item


def path_writer(path: str) -> str:
    """Rewrite resolved imagery paths back to ``snowflake-imagery://``."""
    if parse_stable_uri(path) is not None:
        return path
    for item in _iter_catalog_items():
        if item.kind == KIND_FILE and file_source_path(item.location) == path:
            return make_stable_uri(item.connection_name, item.id)
        if item.kind == KIND_STAGE:
            cache_key = f"{item.connection_name}:{item.id}"
            cached = _URL_CACHE.get(cache_key)
            if cached and cached[0] == path:
                return make_stable_uri(item.connection_name, item.id)
        if item.kind == KIND_ARCGIS:
            source, _provider = arcgis_layer_source(
                item.location, str((item.extra or {}).get("service") or "")
            )
            if source == path or item.location == path:
                return make_stable_uri(item.connection_name, item.id)
    return path


def path_preprocessor(path: str) -> str:
    """Expand a stable URI to a GDAL path / provider URI, or leave unchanged."""
    parsed = parse_stable_uri(path)
    if parsed is None:
        return path
    connection_name, item_id = parsed
    item = find_item(connection_name, item_id)
    if item is None:
        return path
    if item.kind == KIND_FILE:
        return file_source_path(item.location)
    if item.kind == KIND_STAGE:
        return resolve_stage_path(item) or path
    if item.kind == KIND_ARCGIS:
        source, _provider = arcgis_layer_source(
            item.location, str((item.extra or {}).get("service") or "")
        )
        return source
    return path


def resolve_stage_path(item) -> str:
    """Presigned ``/vsicurl/`` path for a stage item (cached briefly)."""
    import time

    cache_key = f"{item.connection_name}:{item.id}"
    cached = _URL_CACHE.get(cache_key)
    now = time.time()
    if cached and cached[1] > now:
        return cached[0]
    url = fetch_presigned_url(item)
    if not url:
        if item.location.startswith("http"):
            return file_source_path(item.location)
        return ""
    path = file_source_path(url)
    _URL_CACHE[cache_key] = (path, now + _URL_TTL_SECONDS)
    return path


def fetch_presigned_url(item) -> str:
    """Call Snowflake ``GET_PRESIGNED_URL`` for the item's stage object."""
    from ...helpers.sql import quote_literal
    from ...managers.sf_connection_manager import SFConnectionManager, build_op_tag

    stage = item.stage_name
    location = item.location
    if not stage or not location:
        return ""
    # Stage name is an identifier from the catalog (validated at item create).
    if not stage.replace("_", "").replace(".", "").isalnum():
        return ""
    sql = f"SELECT GET_PRESIGNED_URL(@{stage}, {quote_literal(location)}, 3600)"
    mgr = SFConnectionManager.get_instance()
    cursor = mgr.execute_query(
        connection_name=item.connection_name,
        query=sql,
        context_information={"connection_name": item.connection_name},
        op_tag=build_op_tag(
            "imagery_presign", connection_name=item.connection_name
        ),
    )
    try:
        row = cursor.fetchone() if cursor else None
        return str(row[0]) if row and row[0] else ""
    finally:
        if cursor is not None:
            cursor.close()


def clear_url_cache() -> None:
    _URL_CACHE.clear()


def register_path_handlers() -> None:
    """Install writer/preprocessor once for the QGIS session."""
    global _REGISTERED
    if _REGISTERED:
        return
    from qgis.core import QgsPathResolver

    # QGIS exposes only set* (replaces). Chain with the previous handlers if any
    # by wrapping — we cannot read the previous callable, so install ours once.
    QgsPathResolver.setPathWriter(path_writer)
    QgsPathResolver.setPathPreprocessor(path_preprocessor)
    _REGISTERED = True


def make_stable_uri(connection_name: str, item_id: str) -> str:
    from .catalog import stable_uri

    return stable_uri(connection_name, item_id)
