"""Spatial filter dialog for downloading Snowflake data within a map extent
or intersecting a QGIS layer / selected-feature geometry.

Lets users set an extent from the canvas, another layer, or by drawing a
rectangle; or use the actual geometry of a project layer (or its selection).
Optionally choose a spatial predicate, add a SQL WHERE and row limit, then
build a filtered SELECT using server-side Snowflake spatial functions.
"""

from __future__ import annotations

from qgis.PyQt.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QDoubleSpinBox,
    QComboBox,
    QPushButton,
    QDialogButtonBox,
    QGroupBox,
    QTextEdit,
    QMessageBox,
    QInputDialog,
    QRadioButton,
    QButtonGroup,
    QApplication,
    QWidget,
)
from qgis.PyQt.QtCore import Qt
from qgis.core import (
    QgsRectangle,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsVectorLayer,
)
from qgis.gui import QgsMapToolExtent, QgsMapLayerComboBox


class SFSpatialFilterDialog(QDialog):
    """Dialog for spatially-filtered download from a Snowflake table."""

    SOURCE_EXTENT = "extent"
    SOURCE_LAYER = "layer"
    SOURCE_SELECTION = "selection"

    def __init__(
        self,
        connection_name,
        schema,
        table,
        geo_column,
        parent=None,
        geo_column_type: str = "GEOGRAPHY",
        srid: int = 4326,
    ):
        super().__init__(parent)
        self.connection_name = connection_name
        self.schema = schema
        self.table = table
        self.geo_column = geo_column
        self.geo_column_type = (geo_column_type or "GEOGRAPHY").upper()
        try:
            self.srid = int(srid) if srid else 4326
        except (TypeError, ValueError):
            self.srid = 4326
        self.extent = None
        self._previous_map_tool = None
        self._extent_tool = None
        self._filter_wkt = None
        self._filter_info = None
        self._updating_geometry = False
        # When True, accept uploads WKT to a session TEMPORARY table instead of
        # inlining it (issue #136 P2).
        self._use_temp_table = False
        self._temp_table_name = None

        self.setWindowTitle("Download with Spatial Filter")
        self.setMinimumWidth(560)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        info = QLabel(
            f"<b>Table:</b> {self.schema}.{self.table}<br>"
            f"<b>Connection:</b> {self.connection_name}"
        )
        layout.addWidget(info)

        source_group = QGroupBox("Spatial Filter Source")
        source_layout = QVBoxLayout(source_group)
        self.source_group = QButtonGroup(self)
        self.radio_extent = QRadioButton("Bounding box (extent)")
        self.radio_layer = QRadioButton("Use layer geometry")
        self.radio_selection = QRadioButton("Use geometry of selected features")
        self.radio_extent.setChecked(True)
        for radio in (self.radio_extent, self.radio_layer, self.radio_selection):
            self.source_group.addButton(radio)
            source_layout.addWidget(radio)
        self.radio_extent.toggled.connect(self._on_source_changed)
        self.radio_layer.toggled.connect(self._on_source_changed)
        self.radio_selection.toggled.connect(self._on_source_changed)
        layout.addWidget(source_group)

        extent_group = QGroupBox("Spatial Extent")
        extent_layout = QVBoxLayout(extent_group)
        self.extent_group = extent_group

        btn_layout = QHBoxLayout()
        self.btn_canvas = QPushButton("Use current map extent")
        self.btn_canvas.clicked.connect(self._use_canvas_extent)
        btn_layout.addWidget(self.btn_canvas)
        self.btn_layer = QPushButton("Use layer extent…")
        self.btn_layer.clicked.connect(self._use_layer_extent)
        btn_layout.addWidget(self.btn_layer)
        self.btn_draw = QPushButton("Draw extent on map")
        self.btn_draw.clicked.connect(self._draw_extent_on_map)
        btn_layout.addWidget(self.btn_draw)
        extent_layout.addLayout(btn_layout)

        coord_layout = QHBoxLayout()
        self.xmin_edit = QLineEdit()
        self.ymin_edit = QLineEdit()
        self.xmax_edit = QLineEdit()
        self.ymax_edit = QLineEdit()
        self.xmin_label = QLabel("xmin:")
        self.ymin_label = QLabel("ymin:")
        self.xmax_label = QLabel("xmax:")
        self.ymax_label = QLabel("ymax:")
        for label, edit in [
            (self.xmin_label, self.xmin_edit),
            (self.ymin_label, self.ymin_edit),
            (self.xmax_label, self.xmax_edit),
            (self.ymax_label, self.ymax_edit),
        ]:
            coord_layout.addWidget(label)
            coord_layout.addWidget(edit)
        extent_layout.addLayout(coord_layout)
        self._update_extent_labels()
        layout.addWidget(extent_group)

        geometry_group = QGroupBox("Layer / Selection Geometry")
        geometry_layout = QVBoxLayout(geometry_group)
        self.geometry_group = geometry_group

        layer_row = QHBoxLayout()
        layer_row.addWidget(QLabel("Layer:"))
        self.layer_combo = QgsMapLayerComboBox()
        try:
            from qgis.core import QgsMapLayerProxyModel

            self.layer_combo.setFilters(QgsMapLayerProxyModel.VectorLayer)
        except Exception:  # nosec B110 - leave default filters if proxy model missing
            pass
        self.layer_combo.layerChanged.connect(self._on_layer_changed)
        layer_row.addWidget(self.layer_combo, stretch=1)
        geometry_layout.addLayout(layer_row)

        self.selection_label = QLabel("")
        self.selection_label.setStyleSheet("color: #555;")
        geometry_layout.addWidget(self.selection_label)

        refresh_row = QHBoxLayout()
        self.btn_refresh_geometry = QPushButton("Refresh geometry from layer")
        self.btn_refresh_geometry.clicked.connect(self._refresh_filter_geometry)
        refresh_row.addWidget(self.btn_refresh_geometry)
        refresh_row.addStretch()
        geometry_layout.addLayout(refresh_row)

        self.geometry_status = QLabel("")
        self.geometry_status.setWordWrap(True)
        geometry_layout.addWidget(self.geometry_status)
        layout.addWidget(geometry_group)

        from ..helpers.spatial_predicate import PREDICATES, PREDICATE_LABELS

        predicate_group = QGroupBox("Spatial Predicate")
        predicate_layout = QVBoxLayout(predicate_group)
        pred_row = QHBoxLayout()
        pred_row.addWidget(QLabel("Predicate:"))
        self.predicate_combo = QComboBox()
        for code, label in zip(PREDICATES, PREDICATE_LABELS):
            self.predicate_combo.addItem(label, code)
        self.predicate_combo.setCurrentIndex(0)
        self.predicate_combo.currentIndexChanged.connect(self._on_predicate_changed)
        pred_row.addWidget(self.predicate_combo, stretch=1)
        predicate_layout.addLayout(pred_row)

        self.distance_row = QWidget()
        distance_layout = QHBoxLayout(self.distance_row)
        distance_layout.setContentsMargins(0, 0, 0, 0)
        self.distance_label = QLabel("Distance:")
        distance_layout.addWidget(self.distance_label)
        self.distance_spin = QDoubleSpinBox()
        self.distance_spin.setDecimals(3)
        self.distance_spin.setRange(0.0, 1_000_000_000.0)
        self.distance_spin.setValue(0.0)
        self.distance_spin.valueChanged.connect(self._update_preview)
        distance_layout.addWidget(self.distance_spin)
        distance_layout.addStretch()
        predicate_layout.addWidget(self.distance_row)
        self._update_distance_ui()
        layout.addWidget(predicate_group)

        filter_group = QGroupBox("Additional Filter")
        filter_layout = QVBoxLayout(filter_group)
        filter_layout.addWidget(QLabel("WHERE clause (optional):"))
        self.where_edit = QTextEdit()
        self.where_edit.setMaximumHeight(60)
        filter_layout.addWidget(self.where_edit)
        layout.addWidget(filter_group)

        limit_layout = QHBoxLayout()
        limit_layout.addWidget(QLabel("Row limit:"))
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 10_000_000)
        self.limit_spin.setValue(50_000)
        self.limit_spin.setSpecialValueText("No limit")
        limit_layout.addWidget(self.limit_spin)
        limit_layout.addStretch()
        layout.addLayout(limit_layout)

        self.sql_preview = QTextEdit()
        self.sql_preview.setReadOnly(True)
        self.sql_preview.setMaximumHeight(100)
        self.sql_preview.setStyleSheet("background-color: #f5f5f5;")
        layout.addWidget(QLabel("SQL Preview:"))
        layout.addWidget(self.sql_preview)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        for edit in (
            self.xmin_edit,
            self.ymin_edit,
            self.xmax_edit,
            self.ymax_edit,
            self.where_edit,
        ):
            edit.textChanged.connect(self._update_preview)
        self.limit_spin.valueChanged.connect(self._update_preview)

        self._on_source_changed()
        self._update_selection_label()
        self._update_preview()

    def _iface(self):
        try:
            from qgis.utils import iface

            return iface
        except Exception:
            return None

    def _filter_source(self) -> str:
        if self.radio_layer.isChecked():
            return self.SOURCE_LAYER
        if self.radio_selection.isChecked():
            return self.SOURCE_SELECTION
        return self.SOURCE_EXTENT

    def _uses_geometry_source(self) -> bool:
        return self._filter_source() in (
            self.SOURCE_LAYER,
            self.SOURCE_SELECTION,
        )

    def _require_lonlat(self) -> bool:
        return self.geo_column_type != "GEOMETRY"

    def _target_crs(self) -> QgsCoordinateReferenceSystem:
        if self.geo_column_type == "GEOMETRY":
            srid = self.srid if self.srid else 0
            if srid:
                crs = QgsCoordinateReferenceSystem.fromEpsgId(int(srid))
                if crs is not None and crs.isValid():
                    return crs
                crs = QgsCoordinateReferenceSystem()
                if crs.createFromSrid(int(srid)) and crs.isValid():
                    return crs
        return QgsCoordinateReferenceSystem("EPSG:4326")

    def _on_source_changed(self, *_args):
        use_extent = self._filter_source() == self.SOURCE_EXTENT
        self.extent_group.setEnabled(use_extent)
        self.geometry_group.setEnabled(not use_extent)
        if not use_extent:
            self._refresh_filter_geometry()
        else:
            self._filter_wkt = None
            self._filter_info = None
            self._use_temp_table = False
            self._temp_table_name = None
            self.geometry_status.setText("")
            self._update_preview()
        self._update_selection_label()

    def _on_layer_changed(self, *_args):
        self._update_selection_label()
        if self._uses_geometry_source():
            self._refresh_filter_geometry()

    def _update_selection_label(self):
        layer = self.layer_combo.currentLayer()
        if layer is None or not isinstance(layer, QgsVectorLayer):
            self.selection_label.setText("No vector layer selected.")
            return
        selected = layer.selectedFeatureCount()
        total = layer.featureCount()
        if selected > 0:
            self.selection_label.setText(
                f"{selected} selected of {total} features on “{layer.name()}”."
            )
        else:
            self.selection_label.setText(
                f"No selection on “{layer.name()}” ({total} features)."
            )

    def _refresh_filter_geometry(self, allow_simplify: bool = False):
        if not self._uses_geometry_source() or self._updating_geometry:
            return
        layer = self.layer_combo.currentLayer()
        selected_only = self._filter_source() == self.SOURCE_SELECTION
        self._filter_wkt = None
        self._filter_info = None

        self._update_selection_label()
        if layer is None or not isinstance(layer, QgsVectorLayer):
            self.geometry_status.setText("Choose a vector layer.")
            self._update_preview()
            return

        from ..helpers.geometry_filter import (
            GeometryFilterError,
            GeometryFilterTooLargeError,
            collect_filter_geometry,
        )

        wait_cursor = getattr(
            getattr(Qt, "CursorShape", Qt), "WaitCursor", Qt.WaitCursor
        )
        QApplication.setOverrideCursor(wait_cursor)
        cursor_overridden = True
        self._updating_geometry = True
        retry_with_simplify = False
        try:
            wkt, info = collect_filter_geometry(
                layer,
                selected_only=selected_only,
                target_crs=self._target_crs(),
                require_lonlat=self._require_lonlat(),
                allow_simplify=allow_simplify,
            )
            self._filter_wkt = wkt
            self._filter_info = info
            self._use_temp_table = False
            self._temp_table_name = None
            status = (
                f"Ready: {info.feature_count} feature(s), "
                f"{info.wkb_type_name or 'geometry'}, "
                f"{info.wkt_chars:,} WKT characters"
            )
            if info.simplified:
                status += (
                    f" (simplified, tolerance={info.simplify_tolerance})"
                )
            self.geometry_status.setText(status)
        except GeometryFilterTooLargeError as exc:
            self.geometry_status.setText(str(exc))
            # Ask once for simplify consent when the user has not already
            # opted in for this refresh; otherwise offer a temp-table upload.
            QApplication.restoreOverrideCursor()
            cursor_overridden = False
            if not allow_simplify:
                reply = QMessageBox.question(
                    self,
                    "Simplify filter geometry?",
                    f"{exc}\n\n"
                    "Simplify the geometry so it fits? "
                    "Intersection results near boundaries may become approximate.",
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    retry_with_simplify = True
                elif exc.wkt:
                    self._offer_temp_table_upload(exc)
            elif exc.wkt:
                self._offer_temp_table_upload(exc)
        except GeometryFilterError as exc:
            self.geometry_status.setText(str(exc))
        except Exception as exc:
            self.geometry_status.setText(f"Could not build filter geometry: {exc}")
        finally:
            self._updating_geometry = False
            if cursor_overridden:
                QApplication.restoreOverrideCursor()
            self._update_preview()

        if retry_with_simplify:
            self._refresh_filter_geometry(allow_simplify=True)

    def _offer_temp_table_upload(self, exc) -> None:
        """Offer uploading an oversized WKT to a Snowflake TEMPORARY table."""
        reply = QMessageBox.question(
            self,
            "Upload filter geometry to Snowflake?",
            f"{exc}\n\n"
            "Upload the full filter geometry to a temporary table in your "
            "Snowflake session instead? The table is dropped after the "
            "download finishes.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._use_temp_table = False
            return
        self._filter_wkt = exc.wkt
        self._use_temp_table = True
        self._filter_info = None
        self.geometry_status.setText(
            f"Ready: upload {exc.wkt_chars:,} WKT characters via temporary table"
        )

    def _extent_crs_authid(self) -> str:
        crs = self._target_crs()
        authid = crs.authid() if crs is not None and crs.isValid() else ""
        return authid or "EPSG:4326"

    def _update_extent_labels(self):
        authid = self._extent_crs_authid()
        self.xmin_label.setText(f"xmin ({authid}):")
        self.ymin_label.setText(f"ymin ({authid}):")
        self.xmax_label.setText(f"xmax ({authid}):")
        self.ymax_label.setText(f"ymax ({authid}):")

    def _set_extent_fields(self, extent: QgsRectangle) -> None:
        self.xmin_edit.setText(f"{extent.xMinimum():.6f}")
        self.ymin_edit.setText(f"{extent.yMinimum():.6f}")
        self.xmax_edit.setText(f"{extent.xMaximum():.6f}")
        self.ymax_edit.setText(f"{extent.yMaximum():.6f}")

    def _transform_extent_to_target_crs(
        self, extent: QgsRectangle, source_crs
    ) -> QgsRectangle:
        target_crs = self._target_crs()
        if (
            source_crs is not None
            and source_crs.isValid()
            and target_crs is not None
            and target_crs.isValid()
            and source_crs != target_crs
        ):
            transform = QgsCoordinateTransform(
                source_crs, target_crs, QgsProject.instance()
            )
            return transform.transformBoundingBox(extent)
        return extent

    def _use_canvas_extent(self):
        try:
            iface = self._iface()
            if iface is None or iface.mapCanvas() is None:
                raise RuntimeError("No map canvas is available.")
            canvas = iface.mapCanvas()
            extent = self._transform_extent_to_target_crs(
                canvas.extent(), canvas.mapSettings().destinationCrs()
            )
            self._set_extent_fields(extent)
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Could not get map extent: {e}")

    def _use_layer_extent(self):
        try:
            layers = [
                layer
                for layer in QgsProject.instance().mapLayers().values()
                if isinstance(layer, QgsVectorLayer) and layer.isValid()
            ]
            if not layers:
                QMessageBox.information(
                    self,
                    "Use layer extent",
                    "No vector layers are in the project.",
                )
                return
            names = [layer.name() for layer in layers]
            chosen, ok = QInputDialog.getItem(
                self,
                "Use layer extent",
                "Layer:",
                names,
                0,
                False,
            )
            if not ok or not chosen:
                return
            layer = next(layer for layer in layers if layer.name() == chosen)
            extent = layer.extent()
            if extent is None or extent.isEmpty() or extent.isNull():
                QMessageBox.information(
                    self,
                    "Use layer extent",
                    "The selected layer has an empty extent.",
                )
                return
            extent = self._transform_extent_to_target_crs(extent, layer.crs())
            self._set_extent_fields(extent)
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Could not use layer extent: {e}")

    def _draw_extent_on_map(self):
        iface = self._iface()
        if iface is None or iface.mapCanvas() is None:
            QMessageBox.warning(self, "Error", "No map canvas is available.")
            return
        canvas = iface.mapCanvas()
        self._previous_map_tool = canvas.mapTool()
        self._extent_tool = QgsMapToolExtent(canvas)
        self._extent_tool.extentChanged.connect(self._on_drawn_extent)
        canvas.setMapTool(self._extent_tool)
        self.showMinimized()
        iface.messageBar().pushMessage(
            "Snowflake",
            "Draw a rectangle on the map for the spatial filter.",
            duration=5,
        )

    def _on_drawn_extent(self, extent: QgsRectangle):
        try:
            iface = self._iface()
            canvas = iface.mapCanvas() if iface is not None else None
            if canvas is not None:
                extent = self._transform_extent_to_target_crs(
                    extent, canvas.mapSettings().destinationCrs()
                )
                if self._previous_map_tool is not None:
                    canvas.setMapTool(self._previous_map_tool)
                elif self._extent_tool is not None:
                    canvas.unsetMapTool(self._extent_tool)
            self._set_extent_fields(extent)
        finally:
            self._extent_tool = None
            self._previous_map_tool = None
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _extent_coords(self):
        return (
            self.xmin_edit.text().strip(),
            self.ymin_edit.text().strip(),
            self.xmax_edit.text().strip(),
            self.ymax_edit.text().strip(),
        )

    def _has_complete_extent(self) -> bool:
        return all(self._extent_coords())

    def _has_geometry_filter(self) -> bool:
        return self._uses_geometry_source() and bool(self._filter_wkt)

    def _selected_predicate(self) -> str:
        data = self.predicate_combo.currentData()
        if data:
            return str(data)
        return "ST_INTERSECTS"

    def _distance_units_label(self) -> str:
        if self.geo_column_type == "GEOMETRY":
            return f"units of {self._extent_crs_authid()}"
        return "meters"

    def _update_distance_ui(self):
        is_dwithin = self._selected_predicate() == "ST_DWITHIN"
        self.distance_row.setVisible(is_dwithin)
        self.distance_label.setText(
            f"Distance ({self._distance_units_label()}):"
        )

    def _on_predicate_changed(self, *_args):
        self._update_distance_ui()
        self._update_preview()

    def _update_preview(self, *args):
        self.sql_preview.setPlainText(self.build_sql(preview=True))

    def _spatial_predicate(
        self,
        quoted_geom: str,
        wkt: str,
        preview: bool = False,
        temp_table: str = None,
    ) -> str:
        from ..helpers.filter_temp_table import filter_temp_subquery
        from ..helpers.geometry_filter import format_wkt_sql_literal
        from ..helpers.spatial_predicate import (
            build_spatial_predicate,
            build_spatial_predicate_from_expr,
        )

        distance = None
        if self._selected_predicate() == "ST_DWITHIN":
            distance = self.distance_spin.value()
        if temp_table:
            return build_spatial_predicate_from_expr(
                quoted_geom,
                filter_temp_subquery(temp_table),
                self.geo_column_type,
                predicate=self._selected_predicate(),
                distance=distance,
            )
        literal = format_wkt_sql_literal(wkt, preview=preview)
        return build_spatial_predicate(
            quoted_geom,
            literal,
            self.geo_column_type,
            self.srid,
            predicate=self._selected_predicate(),
            distance=distance,
        )

    def build_sql(self, preview: bool = False, temp_table: str = None):
        from ..helpers.sql import quote_identifier, predicate_has_statement_breakers

        qs = quote_identifier(self.schema)
        qt = quote_identifier(self.table)
        qg = quote_identifier(self.geo_column)

        sql = f"SELECT * FROM {qs}.{qt}"  # nosec B608 - identifiers escaped via quote_identifier

        conditions = []
        try:
            if self._uses_geometry_source():
                if self._filter_wkt:
                    if self._use_temp_table and preview and not temp_table:
                        conditions.append(
                            f"/* spatial filter via temporary table "
                            f"({len(self._filter_wkt):,} WKT chars) */ TRUE"
                        )
                    else:
                        conditions.append(
                            self._spatial_predicate(
                                qg,
                                self._filter_wkt,
                                preview=preview,
                                temp_table=temp_table
                                if self._use_temp_table
                                else None,
                            )
                        )
            else:
                xmin, ymin, xmax, ymax = self._extent_coords()
                if all([xmin, ymin, xmax, ymax]):
                    try:
                        coords = [float(v) for v in (xmin, ymin, xmax, ymax)]
                    except ValueError:
                        coords = None
                    if coords is not None:
                        x0, y0, x1, y1 = coords
                        wkt = (
                            f"POLYGON(({x0} {y0}, {x1} {y0}, "
                            f"{x1} {y1}, {x0} {y1}, {x0} {y0}))"
                        )
                        conditions.append(
                            self._spatial_predicate(qg, wkt, preview=preview)
                        )
        except ValueError as exc:
            if preview:
                return f"-- {exc}"
            raise

        where_clause = self.where_edit.toPlainText().strip()
        if where_clause and not predicate_has_statement_breakers(where_clause):
            conditions.append(f"({where_clause})")

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        limit = self.limit_spin.value()
        if limit > 0:
            sql += f" LIMIT {limit}"

        return sql

    def _validate_and_accept(self):
        from ..helpers.sql import predicate_has_statement_breakers

        where_clause = self.where_edit.toPlainText().strip()
        has_where = bool(where_clause)

        if self._selected_predicate() == "ST_DWITHIN":
            if self.distance_spin.value() <= 0:
                QMessageBox.warning(
                    self,
                    "Distance required",
                    "ST_DWITHIN requires a Distance greater than zero "
                    f"({self._distance_units_label()}).",
                )
                return

        if self._uses_geometry_source():
            if not self._filter_wkt:
                # Attempt one more refresh in case the user just selected features.
                self._refresh_filter_geometry()
            if not self._filter_wkt:
                QMessageBox.warning(
                    self,
                    "No filter geometry",
                    self.geometry_status.text()
                    or "Could not build a filter geometry from the chosen layer "
                    "or selection. Choose another layer, select features, "
                    "or switch to a bounding-box filter.",
                )
                return
        else:
            has_extent = self._has_complete_extent()
            if not has_extent and not has_where:
                reply = QMessageBox.question(
                    self,
                    "No filter selected",
                    "No spatial extent or WHERE clause is set. "
                    "The query may scan the whole table (subject to the row limit).\n\n"
                    "Continue anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            if has_extent:
                try:
                    coords = [float(v) for v in self._extent_coords()]
                except ValueError:
                    QMessageBox.warning(
                        self,
                        "Invalid extent",
                        "Extent coordinates must be numbers.",
                    )
                    return
                if coords[0] >= coords[2] or coords[1] >= coords[3]:
                    QMessageBox.warning(
                        self,
                        "Invalid extent",
                        "Extent must have xmin < xmax and ymin < ymax.",
                    )
                    return

        if has_where and predicate_has_statement_breakers(where_clause):
            QMessageBox.warning(
                self,
                "Invalid WHERE clause",
                "The WHERE clause contains disallowed SQL tokens "
                "(comments, statement terminators, or set operators such "
                "as UNION). Please provide a single boolean predicate.",
            )
            return

        try:
            # Temp-table uploads build the final SQL in get_parameters() after
            # CREATE TEMPORARY TABLE; avoid inlining the oversized WKT here.
            if not self._use_temp_table:
                self.build_sql(preview=False)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid spatial predicate", str(exc))
            return
        self.accept()

    def get_parameters(self):
        temp_table = None
        if self._use_temp_table and self._filter_wkt:
            from ..helpers.filter_temp_table import create_filter_temp_table

            temp_table = create_filter_temp_table(
                connection_name=self.connection_name,
                wkt=self._filter_wkt,
                geo_column_type=self.geo_column_type,
                srid=self.srid,
                context_information={
                    "connection_name": self.connection_name,
                    "schema_name": self.schema,
                },
            )
            self._temp_table_name = temp_table
        return {
            "connection": self.connection_name,
            "schema": self.schema,
            "table": self.table,
            "geo_column": self.geo_column,
            "sql": self.build_sql(preview=False, temp_table=temp_table),
            "limit": self.limit_spin.value(),
            "temp_table": temp_table,
        }

    def reject(self):
        iface = self._iface()
        if iface is not None and iface.mapCanvas() is not None:
            canvas = iface.mapCanvas()
            if self._extent_tool is not None:
                try:
                    canvas.unsetMapTool(self._extent_tool)
                except Exception:  # nosec B110 - map tool may already be unset; best-effort restore
                    pass
            if self._previous_map_tool is not None:
                try:
                    canvas.setMapTool(self._previous_map_tool)
                except Exception:  # nosec B110 - previous tool may be invalid; must not block dialog close
                    pass
        self._extent_tool = None
        self._previous_map_tool = None
        super().reject()
