"""Implementations behind the ``SFMetadataProvider`` style hooks.

Every hook is inert unless mine grids are enabled and the layer's connection
has a sharing location. Failures are logged and shown in the message bar; the
hooks never raise into QGIS. Loads only run when the connection opted in to
shared default styles (explicit loads go through the plugin dialog instead).

PyQGIS limitation (spike, QGIS 3.44): a Python ``listStyles`` cannot return the
id/name lists (output lists are lost), so ``listStyles`` is deliberately not
overridden (QGIS then reports "not implemented"). The plugin's **Load shared
style** dialog reads the table directly instead.
"""

from __future__ import annotations

from typing import Optional, Tuple

from qgis.core import Qgis, QgsMessageLog

from .. import crs_resolver
from . import service
from .style_store import StyleStore

_LOG = "Snowflake Plugin"


def _warn(message: str) -> None:
    QgsMessageLog.logMessage(message, _LOG, Qgis.MessageLevel.Warning)
    try:
        from qgis.utils import iface

        if iface is not None:
            iface.messageBar().pushMessage(
                "Shared styles", message, level=Qgis.MessageLevel.Warning, duration=8
            )
    except Exception:  # nosec B110 - message bar is best effort
        pass


def _store(uri: str, explicit: bool) -> Optional[StyleStore]:
    """Store for ``uri``; ``explicit`` hooks tell the user when sharing is not set up."""
    if not crs_resolver.is_enabled():
        return None
    try:
        store = service.style_store_for_uri(uri)
    except Exception as e:
        _warn(f"Shared styles: {e}")
        return None
    if store is None and explicit:
        _warn(
            "Shared styles are not set up for this layer's connection. Use "
            "Plugins > Snowflake > Sharing setup (shared styles and projects)..."
        )
    return store


def _auto_load_allowed(uri: str) -> bool:
    from ...helpers.utils import decodeUri

    return service.auto_default_enabled(decodeUri(uri).get("connection_name", ""))


def save_style(uri, qml, sld, name, description, use_as_default) -> bool:
    store = _store(uri, explicit=True)
    if store is None:
        return False
    try:
        store.save(name or "default", qml, sld, description, use_as_default)
        return True
    except Exception as e:
        _warn(f"Could not save the style to Snowflake: {e}")
        return False


def load_stored_style(uri) -> Tuple[str, str, str]:
    """(qml, style name, error) of the shared default style; empty when none/off."""
    if not crs_resolver.is_enabled() or not _auto_load_allowed(uri):
        return "", "", ""
    store = _store(uri, explicit=False)
    if store is None:
        return "", "", ""
    try:
        record = store.default()
    except Exception as e:
        _warn(f"Could not load the shared style: {e}")
        return "", "", str(e)
    return (record.qml, record.name, "") if record else ("", "", "")


def load_style(uri) -> str:
    return load_stored_style(uri)[0]


def get_style_by_id(uri, style_id) -> str:
    store = _store(uri, explicit=False)
    if store is None:
        return ""
    try:
        record = store.by_id(style_id)
    except Exception as e:
        _warn(f"Could not load the shared style: {e}")
        return ""
    return record.qml if record else ""


def style_exists(uri, style_id) -> Tuple[bool, str]:
    store = _store(uri, explicit=False)
    if store is None:
        return False, ""
    try:
        return store.exists(style_id), ""
    except Exception as e:
        return False, str(e)


def delete_style(uri, style_id) -> bool:
    store = _store(uri, explicit=True)
    if store is None:
        return False
    try:
        store.delete(style_id)
        return True
    except Exception as e:
        _warn(f"Could not delete the shared style: {e}")
        return False

