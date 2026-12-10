"""Options for large time-stamped tables: GPS ping windows, bins and topo lines."""

from __future__ import annotations

import typing

from qgis.PyQt.QtCore import QDate, QDateTime, Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
)

from ..local_grid.large_data.window import (
    KIND_GPS,
    KIND_TOPO,
    MAX_RAW_WINDOW_HOURS,
    PLAIN_LOAD_CONFIRMATION,
    classify_columns,
    plain_load_needs_confirmation,
    sanitize_topo_settings,
    validate_window,
)

MODE_PLAIN = "plain"
MODE_LIVE = "live"
MODE_CACHE = "cache"
MODE_BINS = "bins"
MODE_TOPO = "topo"

_TIME_FORMAT = "yyyy-MM-dd HH:mm:ss"
_NONE = "(none)"


class SFWindowDialog(QDialog):
    """Choose how to load a large table that has a timestamp or date column."""

    def __init__(
        self,
        columns: typing.Sequence[typing.Tuple[str, str]],
        geo_column_type: str = "GEOMETRY",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Map-extent loading options")
        self.setMinimumWidth(460)
        groups = classify_columns(columns)
        self._options: typing.Dict[str, typing.Any] = {"mode": MODE_PLAIN}

        layout = QVBoxLayout(self)
        note = QLabel(
            "This table has a timestamp or date column. For GPS pings choose a "
            f"time window (at most {MAX_RAW_WINDOW_HOURS} hours of raw points; a full "
            "day is refused). Use bins for longer spans."
        )
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(note)

        form = QFormLayout()
        self.mode_combo = QComboBox()
        modes = [
            ("Plain map-extent loading (no window)", MODE_PLAIN),
            ("GPS pings: live layer for a time window", MODE_LIVE),
            ("GPS pings: cache window locally (GeoPackage)", MODE_CACHE),
            ("GPS pings: server-side bins (multi-day, point data)", MODE_BINS),
            ("Topo lines: single survey date", MODE_TOPO),
        ]
        for label, mode in modes:
            self.mode_combo.addItem(label, mode)
        self._geo_is_geometry = (geo_column_type or "").upper() == "GEOMETRY"
        if not self._geo_is_geometry:
            for idx in (2, 3):  # cache and bins need planar GEOMETRY
                self.mode_combo.model().item(idx).setEnabled(False)
            self.mode_combo.setItemData(
                2,
                "Local cache needs a GEOMETRY column (mine grid).",
                Qt.ItemDataRole.ToolTipRole,
            )
            self.mode_combo.setItemData(
                3,
                "Server-side bins need a GEOMETRY column (mine grid).",
                Qt.ItemDataRole.ToolTipRole,
            )
        self.mode_combo.currentIndexChanged.connect(self._update_enabled)
        form.addRow("Mode:", self.mode_combo)
        self._geo_note = QLabel(
            ""
            if self._geo_is_geometry
            else "Local cache and server-side bins are available for GEOMETRY "
            "(mine grid) columns only. GEOGRAPHY tables can use a live window."
        )
        self._geo_note.setWordWrap(True)
        self._geo_note.setTextFormat(Qt.TextFormat.PlainText)
        if not self._geo_is_geometry:
            form.addRow("", self._geo_note)

        self.time_combo = QComboBox()
        self.time_combo.addItems(groups["time"] or groups["date"])
        form.addRow("Timestamp column:", self.time_combo)
        now = QDateTime.currentDateTime()
        self.start_edit = QDateTimeEdit(now.addSecs(-3600))
        self.end_edit = QDateTimeEdit(now)
        for edit in (self.start_edit, self.end_edit):
            edit.setDisplayFormat(_TIME_FORMAT)
            edit.setCalendarPopup(True)
        form.addRow("Start:", self.start_edit)
        form.addRow("End:", self.end_edit)

        self.equipment_combo = QComboBox()
        self.equipment_combo.addItem(_NONE)
        self.equipment_combo.addItems(groups["other"] + groups["numeric"])
        form.addRow("Equipment column:", self.equipment_combo)
        self.equipment_edit = QLineEdit()
        self.equipment_edit.setPlaceholderText("Comma-separated ids, e.g. T01, T02")
        form.addRow("Equipment ids:", self.equipment_edit)
        self.refresh_cache = QCheckBox("Re-fetch even if a local cache file exists")
        form.addRow("", self.refresh_cache)

        self.bin_spin = QDoubleSpinBox()
        self.bin_spin.setRange(0.001, 1_000_000)
        self.bin_spin.setDecimals(3)
        self.bin_spin.setValue(50.0)
        form.addRow("Bin size (grid units):", self.bin_spin)

        self.survey_combo = QComboBox()
        self.survey_combo.addItems(groups["date"])
        form.addRow("Survey date column:", self.survey_combo)
        self.survey_edit = QDateEdit(QDate.currentDate())
        self.survey_edit.setCalendarPopup(True)
        form.addRow("Survey date:", self.survey_edit)
        self.elevation_combo = QComboBox()
        self.elevation_combo.addItem(_NONE)
        self.elevation_combo.addItems(groups["numeric"])
        form.addRow("Elevation label column:", self.elevation_combo)
        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(0, 10_000_000)
        self.scale_spin.setSingleStep(500)
        self.scale_spin.setValue(5000)
        self.scale_spin.setSpecialValueText("always visible")
        self.scale_spin.setPrefix("1:")
        form.addRow("Visible when zoomed in to:", self.scale_spin)
        self.simplify_spin = QDoubleSpinBox()
        self.simplify_spin.setRange(0.0, 10.0)
        self.simplify_spin.setSingleStep(0.5)
        self.simplify_spin.setSpecialValueText("off")
        self.simplify_spin.setSuffix(" px")
        form.addRow("Simplify lines:", self.simplify_spin)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_enabled()

    # --- state ----------------------------------------------------------

    def _mode(self) -> str:
        return self.mode_combo.currentData()

    def _update_enabled(self, *_args) -> None:
        mode = self._mode()
        gps = mode in (MODE_LIVE, MODE_CACHE, MODE_BINS)
        for widget in (
            self.time_combo, self.start_edit, self.end_edit,
            self.equipment_combo, self.equipment_edit,
        ):
            widget.setEnabled(gps)
        self.bin_spin.setEnabled(mode == MODE_BINS)
        self.refresh_cache.setEnabled(mode == MODE_CACHE)
        topo = mode == MODE_TOPO
        for widget in (
            self.survey_combo, self.survey_edit, self.elevation_combo,
            self.scale_spin, self.simplify_spin,
        ):
            widget.setEnabled(topo)

    def _equipment_ids(self) -> typing.List[str]:
        return [t.strip() for t in self.equipment_edit.text().split(",") if t.strip()]

    def _build_window(self) -> typing.Dict[str, typing.Any]:
        mode = self._mode()
        if mode == MODE_TOPO:
            day = self.survey_edit.date().toString("yyyy-MM-dd")
            return {
                "kind": KIND_TOPO,
                "time_column": self.survey_combo.currentText(),
                "start": day,
                "end": day,
            }
        window: typing.Dict[str, typing.Any] = {
            "kind": KIND_GPS,
            "time_column": self.time_combo.currentText(),
            "start": self.start_edit.dateTime().toString(_TIME_FORMAT),
            "end": self.end_edit.dateTime().toString(_TIME_FORMAT),
        }
        equipment = self._equipment_ids()
        if equipment:
            window["equipment_column"] = (
                self.equipment_combo.currentText()
                if self.equipment_combo.currentText() != _NONE
                else ""
            )
            window["equipment"] = equipment
        return window

    def _on_accept(self) -> None:
        mode = self._mode()
        if mode == MODE_PLAIN:
            if plain_load_needs_confirmation(True):
                reply = QMessageBox.warning(
                    self,
                    "Map-extent loading options",
                    PLAIN_LOAD_CONFIRMATION + "\n\nContinue with plain loading?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            self._options = {"mode": MODE_PLAIN}
            self.accept()
            return
        window = self._build_window()
        error = validate_window(
            window, max_hours=None if mode == MODE_BINS else MAX_RAW_WINDOW_HOURS
        )
        if error:
            QMessageBox.warning(self, "Map-extent loading options", error)
            return
        self._options = {"mode": mode, "window": window}
        if mode == MODE_CACHE:
            self._options["refresh"] = bool(self.refresh_cache.isChecked())
        if mode == MODE_BINS:
            self._options["bin_size"] = float(self.bin_spin.value())
        if mode == MODE_TOPO:
            elevation = self.elevation_combo.currentText()
            self._options["topo"] = sanitize_topo_settings(
                {
                    "elevation_column": "" if elevation == _NONE else elevation,
                    "min_scale": self.scale_spin.value(),
                    "simplify_px": self.simplify_spin.value(),
                }
            )
        self.accept()

    def options(self) -> typing.Dict[str, typing.Any]:
        return self._options
