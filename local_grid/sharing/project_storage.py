"""QGIS project storage for ``snowflake://`` project URIs (Open From / Save To)."""

from __future__ import annotations

from typing import Optional

from qgis.core import Qgis, QgsApplication, QgsMessageLog, QgsProjectStorage
from qgis.gui import QgsGui, QgsProjectStorageGuiProvider
from qgis.PyQt.QtCore import QDateTime
from qgis.PyQt.QtWidgets import QMessageBox

from . import project_store, service

_LOG = "Snowflake Plugin"


def _report(title: str, message: str) -> None:
    QgsMessageLog.logMessage(f"{title}: {message}", _LOG, Qgis.MessageLevel.Warning)
    try:
        from qgis.utils import iface

        parent = iface.mainWindow() if iface is not None else None
    except Exception:
        parent = None
    QMessageBox.warning(parent, title, message)


def _confirm(title: str, message: str) -> bool:
    try:
        from qgis.utils import iface

        parent = iface.mainWindow() if iface is not None else None
    except Exception:
        parent = None
    answer = QMessageBox.question(
        parent,
        title,
        message,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def upload_project(uri: str, data: bytes, confirm=_confirm) -> Optional["project_store.ProjectInfo"]:
    """Sanitize and upload ``data`` as the project at ``uri``.

    Returns the new catalog info, or ``None`` when refused (secrets found, or
    the user declined overwriting an existing or newer shared project). Errors
    (including ``ProjectSecretsError``) are reported to the user; never
    overwrites silently.
    """
    title = "Save project to Snowflake"
    try:
        parsed = project_store.parse_uri(uri)
        if not parsed.name:
            raise ValueError("Enter a project name.")
        data = service.sanitize_for_upload(data)
        store = service.project_store_for(parsed)
        existing = store.info(parsed.name)
        decision = project_store.check_write(
            existing.updated_at if existing else None, project_store.OPENED.get(uri)
        )
        if decision == project_store.WRITE_STALE and not confirm(
            title,
            f"'{parsed.name}' was changed by {existing.owner or 'someone'} at "
            f"{existing.updated_at} after you opened it. Overwrite their changes?",
        ):
            return None
        if decision == project_store.WRITE_EXISTS and not confirm(
            title,
            f"A shared project named '{parsed.name}' already exists "
            f"(last saved by {existing.owner or 'someone'} at {existing.updated_at}). "
            "Replace it?",
        ):
            return None
        info = store.write(parsed.name, data)
    except Exception as e:
        _report(title, str(e))
        return None
    project_store.OPENED[uri] = info.updated_at
    return info


class SnowflakeProjectStorage(QgsProjectStorage):
    def type(self) -> str:
        return project_store.SCHEME

    def isSupportedUri(self, uri: str) -> bool:
        return uri.startswith(f"{project_store.SCHEME}://")

    def listProjects(self, uri: str):
        try:
            parsed = project_store.parse_uri(uri)
            return service.project_store_for(parsed).list()
        except Exception as e:
            _report("Snowflake projects", str(e))
            return []

    def readProject(self, uri, device, context) -> bool:
        try:
            parsed = project_store.parse_uri(uri)
            data, info = service.project_store_for(parsed).read(parsed.name)
        except Exception as e:
            _report("Open project from Snowflake", str(e))
            return False
        device.write(data)
        device.seek(0)
        project_store.OPENED[uri] = info.updated_at
        return True

    def writeProject(self, uri, device, context) -> bool:
        return upload_project(uri, bytes(device.readAll())) is not None

    def removeProject(self, uri: str) -> bool:
        try:
            parsed = project_store.parse_uri(uri)
            return service.project_store_for(parsed).remove(parsed.name)
        except Exception as e:
            _report("Remove shared project", str(e))
            return False

    def renameProject(self, uri: str, uriNew: str) -> bool:
        try:
            old = project_store.parse_uri(uri)
            new = project_store.parse_uri(uriNew)
            if (old.connection, old.location) != (new.connection, new.location):
                raise ValueError("A project can only be renamed within its own location.")
            return service.project_store_for(old).rename(old.name, new.name)
        except Exception as e:
            _report("Rename shared project", str(e))
            return False

    def readProjectStorageMetadata(self, uri: str):
        metadata = QgsProjectStorage.Metadata()
        try:
            parsed = project_store.parse_uri(uri)
            info = service.project_store_for(parsed).info(parsed.name)
        except Exception:
            return False, metadata
        if info is None:
            return False, metadata
        metadata.name = info.name
        metadata.lastModified = QDateTime.fromString(
            info.updated_at[:19], "yyyy-MM-dd HH:mm:ss"
        )
        return True, metadata


class SnowflakeProjectStorageGui(QgsProjectStorageGuiProvider):
    def type(self) -> str:
        return project_store.SCHEME

    def visibleName(self) -> str:
        return "Snowflake"

    def showLoadGui(self) -> str:
        from .ui import OpenProjectDialog

        dialog = OpenProjectDialog()
        return dialog.selected_uri() if dialog.exec() else ""

    def showSaveGui(self) -> str:
        from .ui import SaveProjectDialog

        dialog = SaveProjectDialog()
        return dialog.selected_uri() if dialog.exec() else ""


_storage: Optional[SnowflakeProjectStorage] = None
_gui: Optional[SnowflakeProjectStorageGui] = None


def register() -> None:
    """Add Snowflake to Project > Open From / Save To (idempotent)."""
    global _storage, _gui
    if _storage is not None:
        return
    _storage = SnowflakeProjectStorage()
    _gui = SnowflakeProjectStorageGui()
    QgsApplication.projectStorageRegistry().registerProjectStorage(_storage)
    QgsGui.projectStorageGuiRegistry().registerProjectStorage(_gui)


def unregister() -> None:
    global _storage, _gui
    if _storage is None:
        return
    QgsGui.projectStorageGuiRegistry().unregisterProjectStorage(_gui)
    QgsApplication.projectStorageRegistry().unregisterProjectStorage(_storage)
    _storage = None
    _gui = None
