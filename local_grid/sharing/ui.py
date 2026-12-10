"""Dialogs for shared styles and projects."""

from __future__ import annotations

import os

from qgis.core import Qgis
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..templates import catalog
from . import project_store, service, style_store
from .location import parse_location

_OK_CANCEL = (
    QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
)


def _main_window():
    try:
        from qgis.utils import iface

        return iface.mainWindow() if iface is not None else None
    except Exception:
        return None


def _error(parent, title: str, error: Exception) -> None:
    QMessageBox.warning(parent, title, str(error))


# --- Setup ------------------------------------------------------------------


class SharingSetupDialog(QDialog):
    """Choose the sharing schema per connection and (optionally) create its objects."""

    def __init__(self, parent=None):
        super().__init__(parent or _main_window())
        self.setWindowTitle("Sharing setup (shared styles and projects)")
        self.setMinimumWidth(560)
        self.connection = QComboBox()
        self.connection.addItems(service.connection_names())
        self.location = QLineEdit()
        self.location.setPlaceholderText("DATABASE.SCHEMA")
        self.auto_default = QCheckBox(
            "Apply the shared default style when a layer from this connection is added"
        )
        self.ddl = QPlainTextEdit()
        self.ddl.setReadOnly(True)
        note = QLabel(
            "Creating the objects runs the SQL below with your current role. "
            "Nothing is created until you press Create objects. If your role "
            "cannot create them, ask an administrator to run the SQL and then "
            "use Save settings."
        )
        note.setWordWrap(True)

        form = QFormLayout()
        form.addRow("Connection", self.connection)
        form.addRow("Sharing location", self.location)
        form.addRow("", self.auto_default)
        create = QPushButton("Create objects")
        save = QPushButton("Save settings")
        close = QPushButton("Close")
        create.clicked.connect(self._create)
        save.clicked.connect(self._save)
        close.clicked.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(self.ddl)
        for button in (create, save, close):
            layout.addWidget(button)

        self.connection.currentIndexChanged.connect(self._load)
        self.location.textChanged.connect(self._refresh_ddl)
        self._load()

    def _load(self) -> None:
        name = self.connection.currentText()
        if not name:
            return
        self.location.setText(service.default_location(name))
        self.auto_default.setChecked(service.auto_default_enabled(name))

    def _refresh_ddl(self) -> None:
        try:
            parse_location(self.location.text())
            self.ddl.setPlainText(
                ";\n\n".join(service.setup_statements(self.location.text())) + ";"
            )
        except ValueError as e:
            self.ddl.setPlainText(str(e))

    def _save(self) -> bool:
        try:
            service.save_settings(
                self.connection.currentText(),
                self.location.text().strip(),
                self.auto_default.isChecked(),
            )
        except ValueError as e:
            _error(self, self.windowTitle(), e)
            return False
        return True

    def _create(self) -> None:
        location = self.location.text().strip()
        try:
            statements = service.setup_statements(location)
            service.run_setup(self.connection.currentText(), location, statements)
        except Exception as e:
            _error(self, "Create sharing objects", e)
            return
        if self._save():
            QMessageBox.information(
                self, self.windowTitle(), f"Sharing objects are ready in {location}."
            )


def open_sharing_setup(iface) -> None:
    if not service.connection_names():
        QMessageBox.information(
            iface.mainWindow(), "Sharing setup", "Add a Snowflake connection first."
        )
        return
    SharingSetupDialog(iface.mainWindow()).exec()


# --- Styles -----------------------------------------------------------------


class SaveStyleDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Save style to Snowflake")
        self.name = QLineEdit()
        self.description = QLineEdit()
        self.is_default = QCheckBox("Use as the default style for this table")
        form = QFormLayout()
        form.addRow("Style name", self.name)
        form.addRow("Description", self.description)
        form.addRow("", self.is_default)
        buttons = QDialogButtonBox(_OK_CANCEL)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)


def _no_store_message(parent, title: str) -> None:
    QMessageBox.information(
        parent,
        title,
        "Shared styles need a table layer (not a SQL query layer) from a "
        "connection that has a sharing location. Use Plugins > Snowflake > "
        "Sharing setup (shared styles and projects)...",
    )


def save_layer_style(parent, layer) -> bool:
    """Save ``layer``'s current style to Snowflake; returns True when stored."""
    from qgis.PyQt.QtXml import QDomDocument

    title = "Save style to Snowflake"
    store = service.layer_style_store(layer) if layer is not None else None
    if store is None:
        _no_store_message(parent, title)
        return False
    dialog = SaveStyleDialog(parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    document = QDomDocument()
    layer.exportNamedStyle(document)
    try:
        store.save(
            dialog.name.text(),
            document.toString(),
            "",
            dialog.description.text(),
            dialog.is_default.isChecked(),
        )
    except Exception as e:
        _error(parent, title, e)
        return False
    QMessageBox.information(parent, title, "The style was saved to Snowflake.")
    return True


class LoadStyleDialog(QDialog):
    def __init__(self, records, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Load shared style")
        self.setMinimumWidth(640)
        self._records = records
        self.table = QTableWidget(len(records), 5)
        self.table.setHorizontalHeaderLabels(
            ["Name", "Author", "Updated", "Default", "Description"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for row, record in enumerate(records):
            for column, text in enumerate(
                (
                    record.name,
                    record.owner,
                    record.updated_at,
                    "yes" if record.is_default else "",
                    record.description,
                )
            ):
                self.table.setItem(row, column, QTableWidgetItem(text))
        if records:
            self.table.selectRow(0)
        buttons = QDialogButtonBox(_OK_CANCEL)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Apply")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(buttons)

    def selected(self):
        row = self.table.currentRow()
        return self._records[row] if 0 <= row < len(self._records) else None


def load_shared_style(parent, layer) -> bool:
    """Pick a shared style for ``layer`` and apply it with ``importNamedStyle``."""
    from qgis.PyQt.QtXml import QDomDocument

    title = "Load shared style"
    store = service.layer_style_store(layer) if layer is not None else None
    if store is None:
        _no_store_message(parent, title)
        return False
    try:
        records = store.list()
    except Exception as e:
        _error(parent, title, e)
        return False
    if not records:
        QMessageBox.information(parent, title, "No shared styles exist for this table yet.")
        return False
    dialog = LoadStyleDialog(records, parent)
    if dialog.exec() != QDialog.DialogCode.Accepted or dialog.selected() is None:
        return False
    try:
        record = store.by_id(dialog.selected().style_id)  # validated QML only
    except Exception as e:
        _error(parent, title, e)
        return False
    if record is None:
        QMessageBox.warning(parent, title, "That style no longer exists.")
        return False
    document = QDomDocument()
    if not document.setContent(record.qml):
        QMessageBox.warning(parent, title, "The stored style could not be parsed.")
        return False
    ok, message = layer.importNamedStyle(document)
    if not ok:
        QMessageBox.warning(parent, title, message or "The style could not be applied.")
        return False
    layer.triggerRepaint()
    return True


def apply_default_styles(layers, project_loading: bool = False) -> None:
    """Apply the shared default style to new layers when the connection opted in.

    Skipped while a project is loading (the project file already carries its styles).
    """
    from qgis.PyQt.QtXml import QDomDocument

    if project_loading:
        return
    for layer in layers:
        try:
            store = service.layer_style_store(layer)
            if store is None:
                continue
            from ...helpers.utils import decodeUri

            if not service.auto_default_enabled(
                decodeUri(layer.source()).get("connection_name", "")
            ):
                continue
            record = store.default()
            if record is None:
                continue
            document = QDomDocument()
            if document.setContent(record.qml) and layer.importNamedStyle(document)[0]:
                layer.triggerRepaint()
        except Exception as e:  # never let a style fetch break layer loading
            from qgis.core import QgsMessageLog

            QgsMessageLog.logMessage(
                f"Shared default style not applied to {layer.name()}: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )


# --- Projects ---------------------------------------------------------------


class _LocationPicker(QComboBox):
    """Connections that have a sharing location configured."""

    def __init__(self):
        super().__init__()
        for name in service.connection_names():
            location = service.get_location(name)
            if location:
                self.addItem(f"{name}  ({location})", (name, location))

    def target(self):
        return self.currentData()


def _ensure_locations(parent, picker: _LocationPicker, title: str) -> bool:
    if picker.count():
        return True
    QMessageBox.information(
        parent,
        title,
        "No connection has a sharing location yet. Use Plugins > Snowflake > "
        "Sharing setup (shared styles and projects)...",
    )
    return False


class OpenProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent or _main_window())
        self.setWindowTitle("Open project from Snowflake")
        self.picker = _LocationPicker()
        self.projects = QListWidget()
        refresh = QPushButton("Refresh")
        buttons = QDialogButtonBox(_OK_CANCEL)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.projects.itemDoubleClicked.connect(lambda _item: self.accept())
        refresh.clicked.connect(self._refresh)
        self.picker.currentIndexChanged.connect(self._refresh)
        layout = QVBoxLayout(self)
        layout.addWidget(self.picker)
        layout.addWidget(self.projects)
        layout.addWidget(refresh)
        layout.addWidget(buttons)
        self._refresh()

    def exec(self) -> int:
        return super().exec() if _ensure_locations(self, self.picker, self.windowTitle()) else 0

    def _refresh(self) -> None:
        self.projects.clear()
        target = self.picker.target()
        if not target:
            return
        connection, location = target
        try:
            store = service.project_store_for(
                project_store.parse_uri(project_store.build_uri(connection, location))
            )
            self.projects.addItems(store.list())
        except Exception as e:
            _error(self, self.windowTitle(), e)

    def selected_uri(self) -> str:
        item = self.projects.currentItem()
        target = self.picker.target()
        if item is None or not target:
            return ""
        return project_store.build_uri(target[0], target[1], item.text())


class SaveProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent or _main_window())
        self.setWindowTitle("Save project to Snowflake")
        self.picker = _LocationPicker()
        self.name = QLineEdit()
        self.name.setPlaceholderText("Project name")
        buttons = QDialogButtonBox(_OK_CANCEL)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.picker)
        layout.addWidget(self.name)
        layout.addWidget(
            QLabel("An existing project with this name is only replaced after you confirm.")
        )
        layout.addWidget(buttons)
        self.picker.currentIndexChanged.connect(self._complete)
        self._complete()

    def exec(self) -> int:
        return super().exec() if _ensure_locations(self, self.picker, self.windowTitle()) else 0

    def _complete(self) -> None:
        target = self.picker.target()
        names = []
        if target:
            try:
                names = service.project_store_for(
                    project_store.parse_uri(project_store.build_uri(*target))
                ).list()
            except Exception:  # nosec B110 - suggestions are optional
                pass
        self.name.setCompleter(QCompleter(names, self.name))

    def _accept(self) -> None:
        try:
            project_store.validate_project_name(self.name.text())
        except ValueError as e:
            _error(self, self.windowTitle(), e)
            return
        self.accept()

    def selected_uri(self) -> str:
        target = self.picker.target()
        return project_store.build_uri(target[0], target[1], self.name.text()) if target else ""


def open_project_file() -> str:
    """Path of the saved local project file, or ``""`` (unsaved or Snowflake-stored)."""
    from qgis.core import QgsProject

    path = QgsProject.instance().fileName()
    return path if path and os.path.isfile(path) else ""


class ShareProjectDialog(QDialog):
    """Promote the open project, the bundled template or a project file."""

    def __init__(self, parent=None):
        super().__init__(parent or _main_window())
        self.setWindowTitle("Share project template")
        self.picker = _LocationPicker()
        self.name = QLineEdit()
        self.use_bundled = QRadioButton("Bundled Drill and Blast template")
        self.use_file = QRadioButton("A .qgz project file")
        self.use_open = QRadioButton("The open project (as last saved)")
        self._open_path = open_project_file()
        self.use_open.setEnabled(bool(self._open_path))
        if self._open_path:
            self.use_open.setToolTip(self._open_path)
            self.use_open.setChecked(True)
        else:
            self.use_bundled.setChecked(True)
        self.path = QLineEdit()
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        form = QFormLayout()
        form.addRow("Location", self.picker)
        form.addRow("Shared name", self.name)
        buttons = QDialogButtonBox(_OK_CANCEL)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        for widget in (
            self.use_open,
            self.use_bundled,
            self.use_file,
            self.path,
            browse,
            buttons,
        ):
            layout.addWidget(widget)

    def exec(self) -> int:
        return super().exec() if _ensure_locations(self, self.picker, self.windowTitle()) else 0

    def _browse(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "Project file", "", "QGIS project (*.qgz *.qgs)"
        )
        if path:
            self.path.setText(path)
            self.use_file.setChecked(True)

    def source_path(self) -> str:
        if self.use_open.isChecked():
            return self._open_path
        if self.use_bundled.isChecked():
            return catalog.project_template_path(catalog.project_template_ids()[0])
        return self.path.text().strip()

    def selected_uri(self) -> str:
        target = self.picker.target()
        return project_store.build_uri(target[0], target[1], self.name.text()) if target else ""


def share_project(iface) -> None:
    """Upload the saved open project, a template or a project file; the open project is not repointed."""
    from .project_storage import upload_project

    parent = iface.mainWindow()
    dialog = ShareProjectDialog(parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    try:
        uri = dialog.selected_uri()
        path = dialog.source_path()
        if not uri or not path:
            raise ValueError("Choose a project file and enter a shared name.")
        with open(path, "rb") as handle:
            data = handle.read()
    except (OSError, ValueError) as e:
        _error(parent, "Share project template", e)
        return
    if upload_project(uri, data) is not None:
        iface.messageBar().pushMessage(
            "Shared project",
            f"Uploaded to {uri}. Colleagues open it with Project > Open From > Snowflake.",
            level=Qgis.MessageLevel.Success,
            duration=8,
        )
