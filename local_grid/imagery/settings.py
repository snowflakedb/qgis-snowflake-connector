"""QSettings persistence for the per-connection imagery catalog."""

from __future__ import annotations

from typing import List

from .catalog import ImageryItem, parse_catalog, serialize_catalog

try:
    from ...helpers.utils import get_qsettings
except ImportError:  # pragma: no cover
    from helpers.utils import get_qsettings


def _group(connection_name: str) -> str:
    return f"connections/{connection_name}/imagery"


def get_catalog(connection_name: str) -> List[ImageryItem]:
    settings = get_qsettings()
    settings.beginGroup(_group(connection_name))
    try:
        raw = settings.value("catalog", "", type=str) or ""
    finally:
        settings.endGroup()
    return parse_catalog(raw, connection_name=connection_name)


def set_catalog(connection_name: str, items: List[ImageryItem]) -> None:
    settings = get_qsettings()
    settings.beginGroup(_group(connection_name))
    try:
        settings.setValue("catalog", serialize_catalog(items))
    finally:
        settings.endGroup()


def upsert_item(connection_name: str, item: ImageryItem) -> ImageryItem:
    items = get_catalog(connection_name)
    item.connection_name = connection_name
    replaced = False
    for idx, existing in enumerate(items):
        if existing.id == item.id:
            items[idx] = item
            replaced = True
            break
    if not replaced:
        items.append(item)
    set_catalog(connection_name, items)
    return item


def remove_item(connection_name: str, item_id: str) -> None:
    items = [i for i in get_catalog(connection_name) if i.id != item_id]
    set_catalog(connection_name, items)


def find_item(connection_name: str, item_id: str):
    for item in get_catalog(connection_name):
        if item.id == item_id:
            return item
    return None
