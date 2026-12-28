"""Connection-dialog section for mapping GEOMETRY SRIDs to local mine grids."""

from __future__ import annotations

from typing import Dict

from qgis.core import QgsApplication, QgsCoordinateReferenceSystem
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .crs_resolver import build_engcrs_wkt, validate_mine_grid_wkt

_COLUMNS = ("SRID", "Name", "Engineering CRS (WKT)")
_TEMPLATES = (
    ("ft", "Add feet grid"),
    ("usft", "Add US survey feet grid"),
    ("m", "Add metres grid"),
)


class MineGridsWidget(QGroupBox):
    """Editable ``{srid: {name, wkt, unit}}`` table."""

    def __init__(self, parent=None) -> None:
        super().__init__("Mine grids (local Cartesian CRS)", parent)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "Map a GEOMETRY SRID (for example 0) to an engineering CRS so "
                "layers keep real units and are never reprojected. Paste a "
                "custom ENGCRS WKT to override a template."
            )
        )
        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(list(_COLUMNS))
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setMinimumHeight(110)
        layout.addWidget(self.table)

        buttons = QHBoxLayout()
        for unit_key, label in _TEMPLATES:
            button = QPushButton(label)
            button.clicked.connect(
                lambda _checked=False, key=unit_key: self.add_template(key)
            )
            buttons.addWidget(button)
        remove = QPushButton("Remove")
        remove.clicked.connect(self._remove_selected)
        buttons.addWidget(remove)
        register = QPushButton("Add to QGIS CRS list")
        register.setToolTip(
            "Register the selected grid in QGIS's custom CRS list so it can be "
            "picked as a project CRS. Nothing is registered unless you click this."
        )
        register.clicked.connect(self._register_selected)
        buttons.addWidget(register)
        layout.addLayout(buttons)

    def add_template(self, unit_key: str) -> None:
        name = f"Mine grid ({unit_key})"
        self._append_row(0, name, build_engcrs_wkt(name, unit_key))

    def _append_row(self, srid: int, name: str, wkt: str) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(str(srid)))
        self.table.setItem(row, 1, QTableWidgetItem(name))
        self.table.setItem(row, 2, QTableWidgetItem(wkt))

    def _remove_selected(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)

    def _register_selected(self) -> None:
        """Explicit action: add the selected row to QGIS's custom CRS list."""
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if len(rows) != 1:
            QMessageBox.information(
                self, "Mine grids", "Select exactly one row to add to the CRS list."
            )
            return
        name = self._cell(rows[0], 1) or "Mine grid"
        wkt = self._cell(rows[0], 2)
        error, _unit = validate_mine_grid_wkt(wkt)
        if error:
            QMessageBox.warning(self, "Mine grids", error)
            return
        crs = QgsCoordinateReferenceSystem.fromWkt(wkt)
        registry = QgsApplication.coordinateReferenceSystemRegistry()
        if registry.addUserCrs(crs, name) < 0:
            QMessageBox.warning(
                self, "Mine grids", "QGIS could not add this CRS to its custom list."
            )
            return
        QMessageBox.information(
            self, "Mine grids", f"'{name}' was added to the QGIS custom CRS list."
        )

    def load(self, grids: Dict[int, Dict[str, str]]) -> None:
        self.table.setRowCount(0)
        for srid in sorted(grids):
            entry = grids[srid]
            self._append_row(srid, entry["name"], entry["wkt"])

    def _cell(self, row: int, column: int) -> str:
        item = self.table.item(row, column)
        return item.text().strip() if item is not None else ""

    def grids(self) -> Dict[int, Dict[str, str]]:
        """Return the validated mapping; raises ``ValueError`` on bad input."""
        result: Dict[int, Dict[str, str]] = {}
        for row in range(self.table.rowCount()):
            try:
                srid = int(self._cell(row, 0))
            except ValueError:
                raise ValueError(
                    f"Mine grids row {row + 1}: SRID must be an integer."
                ) from None
            if srid in result:
                raise ValueError(f"Mine grids: SRID {srid} is listed more than once.")
            wkt = self._cell(row, 2)
            error, unit = validate_mine_grid_wkt(wkt)
            if error:
                raise ValueError(f"Mine grids row {row + 1}: {error}")
            result[srid] = {
                "name": self._cell(row, 1) or f"SRID {srid}",
                "wkt": wkt,
                "unit": unit,
            }
        return result
