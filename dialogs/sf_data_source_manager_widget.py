from ..helpers.data_base import (
    check_table_exceeds_size,
)
from ..helpers.limits import (
    H3_COLUMN_TYPES,
    limit_size_for_table,
)
from ..helpers.messages import (
    LargeDatasetChoice,
    canvas_extent_available,
    get_large_dataset_choice,
    large_spatial_dataset_dialog_text,
)
from ..helpers.utils import (
    get_auth_information,
    get_auth_method_config,
    get_authentification_information,
    get_connection_child_groups,
    prompt_and_get_primary_key,
    get_qsettings,
    on_handle_error,
    remove_connection,
)
from ..tasks.sf_connect_task import SFConnectTask
from ..tasks.sf_convert_column_to_layer_task import (
    SFConvertColumnToLayerTask,
)
from .sf_connection_string_dialog import SFConnectionStringDialog
from ..ui.sf_data_source_manager_widget import Ui_QgsDbSourceSelectBase
from qgis.core import Qgis, QgsApplication, QgsMessageLog
from qgis.gui import QgsAbstractDataSourceWidget
from qgis.PyQt.QtCore import QModelIndex, Qt
from qgis.PyQt.QtGui import QStandardItemModel, QStandardItem
from qgis.PyQt.QtWidgets import QMessageBox, QWidget, QComboBox, QTabWidget
import typing


class SFDataSourceManagerWidget(QgsAbstractDataSourceWidget, Ui_QgsDbSourceSelectBase):
    def __init__(self, parent: typing.Optional[QWidget] = None):
        """
        Initialize the SFDataSourceManagerWidget.

        Args:
            parent (QWidget, optional): The parent widget. Defaults to None.
        """
        super().__init__(parent)
        self.setupUi(self)
        self.cmbConnections: QComboBox
        self._running_tasks = {}
        # SNOW-4134147: invalidate in-flight catalog completions when the user
        # switches connection so stale rows from another alias cannot be used.
        self._catalog_generation = 0
        self._catalog_connection: typing.Optional[str] = None
        self.btnNew.clicked.connect(self.on_btn_new_clicked)
        self.btnConnect.clicked.connect(self.on_btn_connect_clicked)
        self.btnEdit.clicked.connect(self.on_btn_edit_clicked)
        self.btnDelete.clicked.connect(self.on_btn_delete_clicked)
        self.mTablesTreeView.doubleClicked.connect(
            self.on_m_tables_tree_view_double_clicked
        )
        self.cmbConnections.currentIndexChanged.connect(
            self._on_connection_selection_changed
        )
        self.settings = get_qsettings()
        self.model = QStandardItemModel()
        self.set_headers_model()
        self.update_cmb_connections()
        self.deactivate_temp()

    def deactivate_temp(self) -> None:
        """
        Hides the load, save, allow geometryless tables, hold dialog open, and button box widgets.

        This method is used to deactivate temporary widgets in the SFDataSourceManagerWidget.
        """
        self.btnLoad.setVisible(False)
        self.btnSave.setVisible(False)
        self.cbxAllowGeometrylessTables.setVisible(False)
        self.mHoldDialogOpen.setVisible(False)
        self.buttonBox.setVisible(False)

    def _show_information(self, title: str, text: str) -> None:
        """Display an information dialog that renders ``text`` as plain text.

        Snowflake catalog identifiers (schema/table names) come from a Data
        Sharing/Marketplace provider or co-tenant, and the error strings that
        echo them back are equally provider-controlled. A crafted quoted
        identifier can embed rich text such as an ``<img>`` tag whose source is
        a UNC path. QMessageBox's default AutoText format runs
        ``Qt::mightBeRichText()`` on the message and, on a match, renders it as
        HTML and auto-resolves the image source, forcing an outbound SMB/NTLM
        handshake that leaks the endpoint's NetNTLM credentials. Forcing
        ``Qt.TextFormat.PlainText`` renders the value literally and closes the
        CWE-116 output-encoding gap for every dialog raised by this widget
        (SNOW-4134147).
        """
        msg_box = QMessageBox(None)
        msg_box.setIcon(QMessageBox.Icon.Information)
        msg_box.setWindowTitle(title)
        msg_box.setTextFormat(Qt.TextFormat.PlainText)
        msg_box.setText(text)
        msg_box.exec()

    def _on_connection_selection_changed(self, *_args) -> None:
        """Clear the catalog tree when the selected connection changes.

        currentIndexChanged also fires while the combo is rebuilt (clear() +
        re-add in update_cmb_connections), which would otherwise wipe a valid
        tree. Only invalidate when a real, different connection is selected.
        """
        selected_connection = self.cmbConnections.currentText()
        if not selected_connection:
            return
        if selected_connection == self._catalog_connection:
            return
        self._catalog_generation += 1
        self._catalog_connection = None
        self.clean_items_from_model()

    def on_m_tables_tree_view_double_clicked(self, index: QModelIndex) -> bool:
        """
        Handle the double-click event on the tables tree view.

        Args:
            index (QModelIndex): The index of the double-clicked item.

        Returns:
            bool: True if the event was handled successfully, False otherwise.
        """
        try:
            model = index.model()
            qmi_schema = index.siblingAtColumn(0)
            qmi_table = index.siblingAtColumn(1)
            qmi_comment = index.siblingAtColumn(2)
            qmi_column = index.siblingAtColumn(3)
            qmi_data_type = index.siblingAtColumn(4)

            schema = model.data(qmi_schema)
            table = model.data(qmi_table)
            comment = model.data(qmi_comment)
            column = model.data(qmi_column)
            data_type = model.data(qmi_data_type)

            selected_connection = self.cmbConnections.currentText()
            # Reject stale rows left over from another connection's catalog
            # completion (SNOW-4134147).
            if (
                self._catalog_connection is None
                or self._catalog_connection != selected_connection
            ):
                self._show_information(
                    "Stale Catalog Selection",
                    "The selected table belongs to a previous connection. "
                    "Please click Connect again for the current connection "
                    "before loading a layer.",
                )
                return False
            auth_information = get_auth_information(selected_connection)

            context_information = {
                "connection_name": selected_connection,
                "database_name": auth_information["database"],
                "schema_name": schema,
                "table_name": table,
                "geo_column": column,
                "geom_type": data_type,
            }

            table_exceeds_size = check_table_exceeds_size(
                context_information=context_information,
            )

            limit_size = limit_size_for_table(context_information=context_information)

            load_all_rows = False
            extent_mode = False
            if table_exceeds_size:
                if data_type in H3_COLUMN_TYPES:
                    extent_mode = True
                    QgsMessageLog.logMessage(
                        f"H3 table {table} exceeds the "
                        f"{limit_size // 1000}k-row cap; enabling map-extent "
                        "loading (viewport ST_INTERSECTS + LIMIT).",
                        "Snowflake Plugin",
                        Qgis.MessageLevel.Info,
                    )
                else:
                    choice = get_large_dataset_choice(
                        "SFConvertColumnToLayerTask Dataset is too large",
                        large_spatial_dataset_dialog_text(
                            limit_size // 1000,
                            canvas_extent_available(),
                        ),
                    )
                    if choice == LargeDatasetChoice.CANCEL:
                        return False
                    if choice == LargeDatasetChoice.EXTENT_MODE:
                        extent_mode = True
                    elif choice == LargeDatasetChoice.LOAD_ALL:
                        load_all_rows = True
                    elif choice in (
                        LargeDatasetChoice.SAMPLE_EXTENT,
                        LargeDatasetChoice.SAMPLE,
                    ):
                        # Limited layer; iterator samples inside the canvas
                        # extent via ST_INTERSECTS + SAMPLE (#135).
                        load_all_rows = False

            context_information["primary_key"] = prompt_and_get_primary_key(
                context_information=context_information, data_type=data_type
            )

            path = f"/Snowflake/{selected_connection}/{schema}/{table}"

            if (
                selected_connection is not None
                and selected_connection != ""
                and path not in self._running_tasks
            ):
                snowflake_covert_column_to_layer_task = SFConvertColumnToLayerTask(
                    context_information=context_information,
                    path=path,
                    load_all_rows=load_all_rows,
                    extent_mode=extent_mode,
                )
                self._running_tasks[path] = True
                snowflake_covert_column_to_layer_task.on_handle_error.connect(
                    on_handle_error
                )
                snowflake_covert_column_to_layer_task.on_handle_finished.connect(
                    slot=self.on_handle_finished
                )
                QgsApplication.taskManager().addTask(
                    snowflake_covert_column_to_layer_task
                )

            return True

        except Exception as e:
            self._show_information(
                "Double-clicked on Table",
                f"Double-clicked on table failed.\n\nExtended error information:\n{str(e)}",
            )
            return False

    def on_handle_finished(self, path: str) -> None:
        """
        Handles a warning by removing the specified path from the running tasks.

        Args:
            path (str): The path associated with the warning to be handled.

        Returns:
            None
        """
        del self._running_tasks[path]

    def update_cmb_connections(self) -> None:
        """
        Updates the combo box with the available connections.

        This method retrieves the root groups from the settings and populates the combo box
        with the names of these groups. If an exception occurs during the process, an
        information message box is displayed with the error details.

        Returns:
            None
        """
        try:
            root_groups = get_connection_child_groups()
            self.mTablesTreeView.setModel(self.model)
            self.cmbConnections.clear()
            for group in root_groups:
                self.cmbConnections.addItem(group)

            self.refresh()
        except Exception as e:
            self._show_information(
                "Refreshing Connection List",
                f"Refreshing connection list failed.\n\nExtended error information:\n{str(e)}",
            )

    def on_btn_delete_clicked(self) -> None:
        """
        Handle the click event of the delete button.

        This method removes the selected connection from the data source manager widget.
        If a connection is selected, it calls the 'remove_connection' function to delete the connection.
        After deleting the connection, it updates the combo box with the remaining connections.

        Raises:
            Exception: If deleting the connection fails, an exception is raised.

        Returns:
            None
        """
        try:
            selected_connection = self.cmbConnections.currentText()
            if selected_connection is not None and selected_connection != "":
                remove_connection(
                    settings=self.settings, connection_name=selected_connection
                )
                self.update_cmb_connections()
        except Exception as e:
            self._show_information(
                "Deleting Connection",
                f"Deleting connection failed.\n\nExtended error information:\n{str(e)}",
            )

    def on_btn_edit_clicked(self) -> None:
        """
        Opens a dialog window to edit the selected connection.

        Raises:
            Exception: If editing the connection fails.

        Returns:
            None
        """
        try:
            selected_connection = self.cmbConnections.currentText()
            if selected_connection is not None and selected_connection != "":
                another_window = SFConnectionStringDialog(self, selected_connection)
                another_window.update_connections_signal.connect(
                    self.update_cmb_connections
                )
                auth_information = get_authentification_information(
                    self.settings, selected_connection
                )

                index = another_window.cbxConnectionType.findText(
                    auth_information["connection_type"]
                )
                if index != -1:
                    another_window.cbxConnectionType.setCurrentIndex(index)

                another_window.txtName.setText(selected_connection)
                another_window.txtWarehouse.setText(auth_information["warehouse"])
                another_window.txtAccount.setText(auth_information["account"])
                another_window.txtDatabase.setText(auth_information["database"])

                if "role" in auth_information:
                    another_window.txtRole.setText(auth_information["role"])

                if auth_information["password_encrypted"]:
                    m_auth_settings_tab_widget: QTabWidget = (
                        another_window.mAuthSettings.findChild(QTabWidget)
                    )
                    if m_auth_settings_tab_widget:
                        m_auth_settings_tab_widget.setCurrentIndex(0)

                    m_auth_settings_combo_box: QComboBox = (
                        another_window.mAuthSettings.findChild(QComboBox)
                    )

                    auth_method_config = get_auth_method_config(
                        auth_information["config_id"]
                    )

                    for i in range(m_auth_settings_combo_box.count()):
                        m_auth_settings_combo_box.setCurrentIndex(i)
                        if (
                            m_auth_settings_combo_box.currentText()
                            == auth_method_config.name()
                        ):
                            break
                else:
                    another_window.mAuthSettings.setUsername(
                        auth_information["username"]
                    )
                    another_window.mAuthSettings.setPassword(
                        auth_information["password"]
                    )
                another_window.exec()
        except Exception as e:
            self._show_information(
                "Editing Connection",
                f"Editing connection failed.\n\nExtended error information:\n{str(e)}",
            )

    def set_headers_model(self) -> None:
        """
        Set the horizontal header labels for the model.

        Returns:
            None
        """
        self.model.setHorizontalHeaderLabels(
            [
                "Schema",
                "Table",
                "Comment",
                "Columns",
                "Data Type",
                # "Spatial Type",
                "SRID",
            ]
        )

    def clean_items_from_model(self) -> None:
        """
        Clears the items from the model and sets the headers for the model.
        """
        self.model.clear()
        self.set_headers_model()

    def on_btn_connect_clicked(self) -> None:
        """
        Connects to the selected database connection.

        Raises:
            Exception: If the connection fails.
        """
        try:
            selected_connection = self.cmbConnections.currentText()
            if selected_connection is not None and selected_connection != "":
                # SNOW-4134147: do not trust the tree until this connection's
                # own catalog response arrives. Leaving _catalog_connection set
                # here would let a double-click on the previous connection's
                # still-visible rows pass the stale-selection guard. It is only
                # set in on_data_ready once the generation and alias match.
                self._catalog_generation += 1
                generation = self._catalog_generation
                self._catalog_connection = None
                self.clean_items_from_model()
                task = SFConnectTask(
                    selected_connection, catalog_generation=generation
                )
                task.on_data_ready.connect(self.on_data_ready)
                task.on_handle_error.connect(on_handle_error)
                QgsApplication.taskManager().addTask(task)
            else:
                self._show_information(
                    "No Connection Selected",
                    f"No connection selected. {selected_connection}",
                )
        except Exception as e:
            self._show_information(
                "Connect Database",
                f"Connection failed - Check settings and try again.\n\nExtended error information:\n{str(e)}",
            )

    def on_data_ready(
        self,
        connection_name: str,
        catalog_generation: int,
        rows_items: typing.List[QStandardItem],
    ) -> None:
        """
        Handle the event when data is ready.

        Args:
            connection_name (str): Connection alias that produced the rows.
            catalog_generation (int): Generation token captured when Connect ran.
            rows_items (List[QStandardItem]): Catalog rows for the tree model.

        Returns:
            None
        """
        try:
            # Discard completions that no longer match the live selection
            # (user switched connection or started a newer Connect).
            if catalog_generation != self._catalog_generation:
                return
            if connection_name != self.cmbConnections.currentText():
                return
            self._catalog_connection = connection_name
            self.clean_items_from_model()
            for row in rows_items:
                self.model.appendRow(row)
        except Exception as e:
            self._show_information(
                "Data Ready",
                f"Data ready failed.\n\nExtended error information:\n{str(e)}",
            )

    def on_btn_new_clicked(self) -> None:
        """
        Opens a dialog for creating a new Snowflake connection string.

        This method is triggered when the "New" button is clicked. It creates an instance of the SFConnectionStringDialog
        dialog and connects its update_connections_signal to the update_cmb_connections method. The dialog is then executed.
        If an exception occurs during the execution, an information message box is displayed with the error details.

        Raises:
            Exception: If an error occurs during the creation of the new connection.

        """
        try:
            self.sf_connection_string_dialog = SFConnectionStringDialog(self)
            self.sf_connection_string_dialog.update_connections_signal.connect(
                self.update_cmb_connections
            )
            self.sf_connection_string_dialog.exec()
        except Exception as e:
            self._show_information(
                "New Connection",
                f"Creating new connection failed.\n\nExtended error information:\n{str(e)}",
            )

