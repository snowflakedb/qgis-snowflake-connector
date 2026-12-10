"""Menu actions for mine-map presentation: styles, blast atlas PDFs, templates."""

from __future__ import annotations

from qgis.core import Qgis, QgsMapLayer, QgsProject
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from .layouts import expressions
from .styles import registry
from .templates import catalog


def _vector_layers() -> list:
    layers = [
        layer
        for layer in QgsProject.instance().mapLayers().values()
        if layer.type() == QgsMapLayer.LayerType.VectorLayer
    ]
    return sorted(layers, key=lambda lyr: lyr.name().lower())


def _layer_combo(layers) -> QComboBox:
    combo = QComboBox()
    for layer in layers:
        combo.addItem(layer.name(), layer.id())
    return combo


def _fill_fields(combo: QComboBox, layer, preferred: str = "") -> None:
    combo.clear()
    if layer is None:
        return
    names = [f.name() for f in layer.fields()]
    combo.addItems(names)
    if preferred in names:
        combo.setCurrentText(preferred)


class ApplyStyleDialog(QDialog):
    def __init__(self, layers, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Apply mine-map style")
        self._layers = {layer.id(): layer for layer in layers}
        self.layer_combo = _layer_combo(layers)
        self.style_combo = QComboBox()
        for meta in registry.list_styles():
            self.style_combo.addItem(meta["title"], meta["id"])
        self.field_combo = QComboBox()
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setDecimals(3)
        self.tolerance.setRange(0.0, 1_000_000.0)
        self.hint = QLabel()
        self.hint.setWordWrap(True)

        form = QFormLayout()
        form.addRow("Layer", self.layer_combo)
        form.addRow("Style", self.style_combo)
        form.addRow("Value field", self.field_combo)
        form.addRow("Tolerance (grid units)", self.tolerance)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        save_shared = QPushButton("Save to Snowflake...")
        save_shared.setToolTip(
            "Save the layer's current style (apply a style first if needed) "
            "to the shared style table"
        )
        load_shared = QPushButton("Load shared style...")
        load_shared.setToolTip("Apply a style a colleague saved for this table")
        save_shared.clicked.connect(self._save_shared)
        load_shared.clicked.connect(self._load_shared)
        shared_row = QHBoxLayout()
        shared_row.addWidget(save_shared)
        shared_row.addWidget(load_shared)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        layout.addLayout(shared_row)
        layout.addWidget(buttons)

        self.layer_combo.currentIndexChanged.connect(self._refresh)
        self.style_combo.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _save_shared(self) -> None:
        from .sharing import ui as sharing_ui

        sharing_ui.save_layer_style(self, self.layer())

    def _load_shared(self) -> None:
        from .sharing import ui as sharing_ui

        sharing_ui.load_shared_style(self, self.layer())

    def _refresh(self) -> None:
        meta = registry.get_style(self.style_combo.currentData())
        _fill_fields(self.field_combo, self.layer(), meta["field"])
        diverging = meta["kind"] == registry.KIND_DIVERGING
        self.tolerance.setEnabled(diverging)
        if diverging:
            self.tolerance.setValue(float(meta["default_tolerance"]))
        self.hint.setText(meta["description"])

    def layer(self):
        return self._layers.get(self.layer_combo.currentData())

    def selection(self):
        style_id = self.style_combo.currentData()
        meta = registry.get_style(style_id)
        tolerance = (
            self.tolerance.value() if meta["kind"] == registry.KIND_DIVERGING else None
        )
        return self.layer(), style_id, self.field_combo.currentText(), tolerance


def apply_mine_map_style(iface) -> None:
    from .styles.apply_qml import apply_bundled_style

    layers = _vector_layers()
    if not layers:
        QMessageBox.information(
            iface.mainWindow(), "Apply mine-map style", "There are no vector layers."
        )
        return
    dialog = ApplyStyleDialog(layers, iface.mainWindow())
    active = iface.activeLayer()
    if active is not None:
        index = dialog.layer_combo.findData(active.id())
        if index >= 0:
            dialog.layer_combo.setCurrentIndex(index)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    layer, style_id, field, tolerance = dialog.selection()
    try:
        apply_bundled_style(layer, style_id, field, tolerance)
    except ValueError as e:
        QMessageBox.warning(iface.mainWindow(), "Apply mine-map style", str(e))
        return
    iface.messageBar().pushMessage(
        "Mine-map style",
        f"Applied '{style_id}' to {layer.name()}.",
        level=Qgis.MessageLevel.Success,
        duration=5,
    )


class AtlasExportDialog(QDialog):
    def __init__(self, layers, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export blast atlas PDF")
        self._layers = {layer.id(): layer for layer in layers}
        self.layer_combo = _layer_combo(layers)
        self.field_combo = QComboBox()
        self.ids_edit = QLineEdit()
        self.ids_edit.setPlaceholderText("blank = every blast")
        self.folder_edit = QLineEdit()
        pick = QPushButton("Browse...")
        pick.clicked.connect(self._pick_folder)

        form = QFormLayout()
        form.addRow("Blast polygons layer", self.layer_combo)
        form.addRow("Blast id field", self.field_combo)
        form.addRow("Only blast ids", self.ids_edit)
        form.addRow("Output folder", self.folder_edit)
        form.addRow("", pick)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.layer_combo.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self) -> None:
        _fill_fields(self.field_combo, self._layers.get(self.layer_combo.currentData()), "BLAST_ID")

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Output folder")
        if folder:
            self.folder_edit.setText(folder)


def export_blast_atlas(iface) -> None:
    from .layouts import atlas

    polygons = [
        layer
        for layer in _vector_layers()
        if layer.geometryType() == Qgis.GeometryType.Polygon
    ]
    if not polygons:
        QMessageBox.information(
            iface.mainWindow(), "Export blast atlas PDF", "There are no polygon layers."
        )
        return
    dialog = AtlasExportDialog(polygons, iface.mainWindow())
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    layer = dialog._layers.get(dialog.layer_combo.currentData())
    field = dialog.field_combo.currentText()
    folder = dialog.folder_edit.text().strip()
    if not folder:
        QMessageBox.warning(iface.mainWindow(), "Export blast atlas PDF", "Choose an output folder.")
        return
    flt = expressions.filter_expression(field, expressions.parse_blast_ids(dialog.ids_edit.text()))
    project = QgsProject.instance()
    try:
        layout = atlas.ensure_atlas_layout(project, layer, field, flt)
        count, error = atlas.export_blast_pdfs(layout, folder)
    except ValueError as e:
        QMessageBox.warning(iface.mainWindow(), "Export blast atlas PDF", str(e))
        return
    if error:
        QMessageBox.warning(iface.mainWindow(), "Export blast atlas PDF", error)
        return
    iface.messageBar().pushMessage(
        "Blast atlas",
        f"Exported {count} PDF file(s) to {folder}.",
        level=Qgis.MessageLevel.Success,
        duration=8,
    )


def new_mine_map_from_template(iface) -> None:
    parent = iface.mainWindow()
    template_id = catalog.project_template_ids()[0]
    target, _filter = QFileDialog.getSaveFileName(
        parent,
        f"New mine map from template: {catalog.project_template_title(template_id)}",
        "",
        "QGIS project (*.qgz)",
    )
    if not target:
        return
    try:
        path = catalog.copy_project_template(template_id, target)
    except (FileExistsError, FileNotFoundError, OSError) as e:
        QMessageBox.warning(parent, "New mine map from template", str(e))
        return
    if not iface.newProject(True):  # user cancelled the save-changes prompt
        return
    if not QgsProject.instance().read(path):
        QMessageBox.warning(
            parent, "New mine map from template", f"Could not open {path}."
        )
        return
    iface.messageBar().pushMessage(
        "Mine map",
        "Set the project CRS to your mine grid and point the placeholder layers "
        "at your Snowflake tables (see the mine-map templates guide).",
        level=Qgis.MessageLevel.Info,
        duration=10,
    )


def open_sharing_setup(iface) -> None:
    from .sharing import ui as sharing_ui

    sharing_ui.open_sharing_setup(iface)


def share_project_template(iface) -> None:
    from .sharing import ui as sharing_ui

    sharing_ui.share_project(iface)
