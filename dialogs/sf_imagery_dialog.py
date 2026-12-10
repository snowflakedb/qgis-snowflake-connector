"""Add a site imagery entry (local/COG, ArcGIS, or Snowflake stage)."""

from __future__ import annotations

import typing

from qgis.PyQt.QtCore import QDate, Qt
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from ..local_grid.crs_resolver import get_mine_grids
from ..local_grid.imagery.catalog import (
    KIND_ARCGIS,
    KIND_FILE,
    KIND_STAGE,
    ImageryItem,
    new_item_id,
    normalize_item,
    validate_item,
)

_KINDS = [
    ("Local / shared path or HTTPS GeoTIFF/COG", KIND_FILE),
    ("ArcGIS ImageServer / WMTS URL", KIND_ARCGIS),
    ("Snowflake stage (presigned COG)", KIND_STAGE),
]


class SFImageryDialog(QDialog):
    def __init__(self, connection_name: str, parent=None) -> None:
        super().__init__(parent)
        self.connection_name = connection_name
        self.setWindowTitle("Add site imagery")
        self.setMinimumWidth(480)
        self._item: typing.Optional[ImageryItem] = None

        layout = QVBoxLayout(self)
        note = QLabel(
            "Imagery is an underlay in the mine-grid CRS. Prefer a Cloud "
            "Optimized GeoTIFF (or GeoTIFF with overviews) for smooth pan/zoom."
        )
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(note)

        form = QFormLayout()
        self.kind_combo = QComboBox()
        for label, kind in _KINDS:
            self.kind_combo.addItem(label, kind)
        self.kind_combo.currentIndexChanged.connect(self._update_enabled)
        form.addRow("Source:", self.kind_combo)

        self.site_edit = QLineEdit()
        self.site_edit.setPlaceholderText("e.g. Morenci")
        form.addRow("Site:", self.site_edit)
        self.title_edit = QLineEdit()
        form.addRow("Title (optional):", self.title_edit)
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        form.addRow("Acquisition date:", self.date_edit)

        loc_row = QHBoxLayout()
        self.location_edit = QLineEdit()
        self.browse_btn = QPushButton("Browse…")
        self.browse_btn.clicked.connect(self._browse)
        loc_row.addWidget(self.location_edit, stretch=1)
        loc_row.addWidget(self.browse_btn)
        form.addRow("Location:", loc_row)

        self.srid_spin = QSpinBox()
        self.srid_spin.setRange(-1, 2_000_000_000)
        self.srid_spin.setSpecialValueText("(none)")
        self.srid_spin.setValue(-1)
        grids = get_mine_grids(connection_name)
        if 0 in grids:
            self.srid_spin.setValue(0)
        elif grids:
            self.srid_spin.setValue(min(grids))
        form.addRow("Mine-grid SRID:", self.srid_spin)

        self.catalog_edit = QLineEdit()
        self.catalog_edit.setPlaceholderText('e.g. "DB"."PUBLIC"."IMAGERY_ITEMS"')
        form.addRow("Catalog table:", self.catalog_edit)
        self.stage_edit = QLineEdit()
        self.stage_edit.setPlaceholderText("e.g. IMAGERY_STAGE")
        form.addRow("Stage name:", self.stage_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_enabled()

    def _kind(self) -> str:
        return self.kind_combo.currentData()

    def _update_enabled(self, *_args) -> None:
        kind = self._kind()
        self.browse_btn.setEnabled(kind == KIND_FILE)
        stage = kind == KIND_STAGE
        self.catalog_edit.setEnabled(stage)
        self.stage_edit.setEnabled(stage)
        if kind == KIND_FILE:
            self.location_edit.setPlaceholderText("/path/to/site.tif or https://…")
        elif kind == KIND_ARCGIS:
            self.location_edit.setPlaceholderText("https://…/ImageServer or WMTS URL")
        else:
            self.location_edit.setPlaceholderText("Object path on the stage")

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose GeoTIFF / COG",
            "",
            "GeoTIFF (*.tif *.tiff *.TIF *.TIFF);;All files (*)",
        )
        if path:
            self.location_edit.setText(path)

    def _on_accept(self) -> None:
        raw = {
            "id": new_item_id(),
            "site": self.site_edit.text().strip(),
            "title": self.title_edit.text().strip(),
            "acquisition_date": self.date_edit.date().toString("yyyy-MM-dd"),
            "kind": self._kind(),
            "location": self.location_edit.text().strip(),
            "catalog_table": self.catalog_edit.text().strip(),
            "stage_name": self.stage_edit.text().strip(),
            "connection_name": self.connection_name,
        }
        if self.srid_spin.value() >= 0:
            raw["srid"] = self.srid_spin.value()
        error = validate_item(raw)
        if error:
            QMessageBox.warning(self, "Add site imagery", error)
            return
        try:
            self._item = normalize_item(raw, connection_name=self.connection_name)
        except ValueError as e:
            QMessageBox.warning(self, "Add site imagery", str(e))
            return
        self.accept()

    def item(self) -> typing.Optional[ImageryItem]:
        return self._item
