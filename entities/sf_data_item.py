from ..managers.sf_connection_manager import SFConnectionManager
from ..helpers.data_base import (
    check_table_exceeds_size,
    get_srid_from_table_geo_column,
    limit_size_for_table,
    get_column_iterator,
    get_features_iterator,
    get_table_geo_columns,
    get_table_iterator,
)
from ..helpers.limits import H3_COLUMN_TYPES
from ..helpers.map_zoom import zoom_canvas_to_layer
from ..helpers.messages import (
    LargeDatasetChoice,
    canvas_extent_available,
    get_large_dataset_choice,
    large_spatial_dataset_dialog_text,
)
from ..helpers.utils import (
    connection_uri_token,
    decodeUri,
    get_auth_information,
    get_auth_method_config,
    get_authentification_information,
    get_connection_child_groups,
    get_path_nodes,
    prompt_and_get_primary_key,
    get_qsettings,
    on_handle_error,
    on_handle_warning,
    remove_connection,
)
from ..helpers.sql import qualified_table_name, quote_literal
from ..local_grid.large_data.discovery import list_table_columns
from ..local_grid.large_data.window import build_binning_sql, classify_columns
from ..local_grid import crs_resolver as local_grid_crs
from ..tasks.sf_window_cache_task import SFWindowCacheTask
from ..tasks.sf_convert_column_to_layer_task import SFConvertColumnToLayerTask
from ..tasks.sf_convert_sql_query_to_layer_task import SFConvertSQLQueryToLayerTask
from ..dialogs.sf_connection_string_dialog import SFConnectionStringDialog
from ..dialogs.sf_spatial_filter_dialog import SFSpatialFilterDialog
from qgis.PyQt.QtCore import pyqtSignal, Qt
from qgis.core import (
    QgsDataItem,
    Qgis,
    QgsApplication,
    QgsErrorItem,
    QgsMessageLog,
    QgsProject,
    QgsVectorLayer
)
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QMessageBox, QAction, QWidget, QTabWidget, QComboBox, QDialog
import os
import typing

_IMAGES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "images")


class SFDataItem(QgsDataItem):
    message_handler = pyqtSignal(str, str)

    def __init__(
        self,
        type: Qgis.BrowserItemType,
        parent: "SFDataItem",
        name: str,
        path: str,
        provider_key: str,
        item_type: str,
        icon_path: str,
        clean_name: str,
        connection_name: str = None,
        geom_column: str = None,
        geom_type: str = None,
    ) -> None:
        """
        Initializes a SFDataItem object.

        Args:
            type (Qgis.BrowserItemType): The type of the browser item.
            parent (SFDataItem): The parent item of the browser item.
            name (str): The name of the browser item.
            path (str): The path of the browser item.
            provider_key (str): The provider key of the browser item.
            item_type (str): The type of the item.
            icon_path (str): The path to the icon of the browser item.
            connection_name (str, optional): The name of the connection. Defaults to None.
        """
        super().__init__(type, parent, name, path, provider_key)
        self.item_type = item_type
        self.settings = get_qsettings()
        self.setIcon(QIcon(icon_path))
        self.connection_name = connection_name
        self.message_handler.connect(self.on_message_handler)
        self.clean_name = clean_name
        self.geom_column = geom_column
        self.geom_type = geom_type
        self._running_tasks = {}

    def createChildren(self) -> typing.List["QgsDataItem"]:
        """
        Creates and returns a list of child QgsDataItem objects based on the item type.

        Returns:
            List[QgsDataItem]: A list of child QgsDataItem objects.

        Raises:
            Exception: If an error occurs during the creation of child items.
        """
        children: typing.List["SFDataItem"] = []
        try:
            if self.item_type in ("field", "table_no_geom"):
                pass
            elif self.item_type == "root":
                self.create_root_item(children)
            elif self.item_type == "schema":
                self.create_schema_item(children)

            elif self.item_type == "table":
                self.create_table_item(children)

            elif self.item_type == "table_group":
                self.create_table_group_item(children)

            elif self.item_type == "fields":
                self.create_fields_item(children)
            elif self.item_type == "imagery":
                self.create_imagery_item(children)
            elif self.item_type == "imagery_entry":
                pass
            else:
                self.create_default_item(children)
                if self.item_type == "connection" and local_grid_crs.is_enabled():
                    self._append_imagery_folder(children)

            return children

        except Exception as e:
            error_item = QgsErrorItem(
                self,
                f"SFDataItem - Data item children creation failed.\n\nExtended error information:\n{str(e)}",
                self.path() + "/error",
            )
            children.append(error_item)
        return children

    def create_default_item(self, children: typing.List["SFDataItem"]) -> None:
        """
        Creates default items and appends them to the provided children list.

        This method retrieves query metadata and uses it to fetch features from a data source.
        If the item type is "connection" and the connection type is "Single sign-on (SSO)",
        it emits a message indicating that SSO authorization is required.

        Args:
            children (typing.List["SFDataItem"]): A list to which the created data items will be appended.

        Returns:
            None
        """
        auth_information, column_name, children_item_type, query = (
            self._get_query_metadata()
        )
        if (
            self.item_type == "connection"
            and auth_information["connection_type"] == "Single sign-on (SSO)"
        ):
            self.parent().message_handler.emit(
                "Single Sign-On (SSO) Authorization Required",
                "Please check your third-party authentication application to authorize the connection. Ensure that any required permissions or approvals are granted to complete the Single Sign-On (SSO) process..",
            )

        feature_iterator = get_features_iterator(
            auth_information, query, self.connection_name
        )

        for feat in feature_iterator:
            item = self._create_data_item(
                name=feat.attribute(column_name),
                type=children_item_type,
                connection_name=self.connection_name,
                clean_name=feat.attribute(column_name),
            )
            children.append(item)
        feature_iterator.close()

    def create_root_item(self, children: typing.List["SFDataItem"]) -> None:
        """
        Creates root items and appends them to the provided children list.

        This method retrieves the root groups from the settings and creates a data item
        for each group. The created data items are then appended to the provided children list.

        Args:
            children (List[SFDataItem]): A list to which the created root items will be appended.

        Returns:
            None
        """
        root_groups = get_connection_child_groups()
        for group in root_groups:
            item = self._create_data_item(
                name=group,
                type="connection",
                connection_name=group,
                clean_name=group,
            )
            children.append(item)

    def create_schema_item(self, children: typing.List["SFDataItem"]) -> None:
        """
        Creates schema items and appends them to the provided children list.

        This method iterates over features obtained from a schema iterator and creates
        data items based on the feature attributes. It handles naming conflicts by
        appending column names to the item names if necessary.

        Args:
            children (typing.List["SFDataItem"]): A list to which the created schema items will be appended.

        Returns:
            None
        """
        columns = get_table_geo_columns(self.connection_name, self.clean_name)
        columns.sort(key=lambda x: x.attribute(0))

        children_item_type = "table"

        items_metadata = []
        geo_table_names = set()

        for feat in columns:
            item_name = feat.attribute(0)
            geo_table_names.add(feat.attribute(0))
            if len(items_metadata) > 0:
                last_child = children[-1]
                last_item_metadata = items_metadata[-1]

                if last_child.name() == feat.attribute(0):
                    last_child.setName(
                        f"{last_child.name()}.{last_item_metadata['column_name']}"
                    )
                    item_name = f"{feat.attribute(0)}.{feat.attribute(1)}"

            item = self._create_data_item(
                name=item_name,
                type=children_item_type,
                connection_name=self.connection_name,
                clean_name=feat.attribute(0),
                geom_type=feat.attribute(2),
            )
            item.geom_column = feat.attribute(1)
            children.append(item)
            items_metadata.append(
                {
                    "table_name": feat.attribute(0),
                    "column_name": feat.attribute(1),
                }
            )

        # Add non-geometry tables under a separate group
        all_tables = get_table_iterator(self.settings, self.connection_name, self.clean_name)
        non_geo_tables = []
        for feat in all_tables:
            table_name = feat.attribute(0)
            if table_name not in geo_table_names:
                non_geo_tables.append(table_name)
        
        if non_geo_tables:
            # Create a group item for non-geometry tables
            group_item = self._create_data_item(
                name="Tables (no geometry)",
                type="table_group",
                connection_name=self.connection_name,
                clean_name="",
                geom_type="",
            )
            # Stash the table names so the group builds its children lazily in
            # createChildren(). Adding them eagerly via addChildItem() left the
            # group unpopulated, so expanding it re-ran createChildren() and fell
            # through to _get_query_metadata() with an unhandled item_type. See
            # issue #118.
            group_item.non_geo_tables = sorted(non_geo_tables)
            children.append(group_item)

        # If no tables found at all, show informative message
        if not geo_table_names and not non_geo_tables:
            error_item = QgsErrorItem(
                self,
                "No accessible tables found in this schema",
                f"{self.path()}/error"
            )
            children.append(error_item)

    def create_table_group_item(self, children: typing.List["SFDataItem"]) -> None:
        """
        Creates the child items for the "Tables (no geometry)" group.

        The non-geometry table names are stashed on the group item by
        create_schema_item so they can be built lazily here, avoiding the
        _get_query_metadata() path that does not handle this item type.

        Args:
            children (typing.List["SFDataItem"]): A list to which the created
                                                  table items will be appended.

        Returns:
            None
        """
        for table_name in getattr(self, "non_geo_tables", []):
            item = self._create_data_item(
                name=table_name,
                type="table_no_geom",
                connection_name=self.connection_name,
                clean_name=table_name,
                geom_type="",
            )
            item.geom_column = None
            children.append(item)

    def create_table_item(self, children: typing.List["SFDataItem"]) -> None:
        """
        Creates a table item and appends it to the provided list of children.

        This method creates a data item with the name "Fields" and type "fields",
        sets its capabilities to have no capabilities, and then appends it to the
        provided list of children.

        Args:
            children (typing.List["SFDataItem"]): The list to which the created item will be appended.

        Returns:
            None
        """
        item = self._create_data_item(
            name="Fields",
            type="fields",
            connection_name=self.connection_name,
            clean_name="Fields",
        )
        item.setCapabilitiesV2(
            Qgis.BrowserItemCapabilities(Qgis.BrowserItemCapability.NoCapabilities)
        )
        children.append(item)

    def create_fields_item(self, children: typing.List["SFDataItem"]) -> None:
        """
        Creates field items and appends them to the provided children list.

        This method iterates over features obtained from a column iterator and creates
        data items for each feature. It filters out geometry and geography columns that
        do not match the table's geometry column. Each created data item is appended to
        the provided children list.

        Args:
            children (typing.List["SFDataItem"]): A list to which the created field items
                                                  will be appended.

        Returns:
            None
        """
        table_data_item = self.parent()
        feature_iterator = get_column_iterator(
            self.settings, self.connection_name, table_data_item
        )

        for feat in feature_iterator:
            is_geo_column = table_data_item.geom_column == feat.attribute(0)
            if (
                feat.attribute(1)
                in [
                    "GEOMETRY",
                    "GEOGRAPHY",
                ]
                and not is_geo_column
            ):
                continue
            item = self._create_data_item(
                name=feat.attribute(0),
                type="field",
                connection_name=self.connection_name,
                clean_name=feat.attribute(0),
                icon_path=os.path.join(_IMAGES_DIR, "fields", f"{self.get_field_type_svg_name(feat.attribute(1), feat.attribute(2), is_geo_column)}.svg"),
            )
            children.append(item)
        feature_iterator.close()

    def get_field_type_svg_name(
        self, field_type: str, field_pression: int, is_geo_column: bool
    ) -> str:
        snowflake_types = {
            "ARRAY": "array",
            "BINARY": "binary",
            "BOOLEAN": "bool",
            "TEXT": "text",
            "DATE": "date",
            "FLOAT": "float",
            "GEOGRAPHY": "geometry",
            "GEOMETRY": "geometry",
            "OBJECT": "text",
            "TIMESTAMP_LTZ": "dateTime",
            "TIMESTAMP_NTZ": "dateTime",
            "TIMESTAMP_TZ": "dateTime",
            "TIME": "time",
            "VARIANT": "text",
        }

        if field_type == "NUMBER":
            if is_geo_column:
                return "h3"
            elif field_pression > 0:
                return "float"
            return "integer"
        elif field_type == "TEXT":
            if is_geo_column:
                return "h3"
            return "text"
        else:
            if field_type in snowflake_types:
                return snowflake_types[field_type]
            else:
                return "text"

    def _get_query_metadata(self) -> typing.Tuple[dict, str, str, str]:
        """
        Retrieves the query metadata for the Snowflake data item.
        Returns:
            A tuple containing the following elements:
            - auth_information (dict): The authentication information for the Snowflake connection.
            - column_name (str): The name of the column used for filtering.
            - children_item_type (str): The type of children items.
            - query (str): The SQL query used to retrieve the metadata.
        """
        auth_information = get_authentification_information(
            self.settings, self.connection_name
        )

        schema_filter = ""
        table_filter = ""
        if self.item_type == "root":
            column_name = ""
            children_item_type = "connection"
        elif self.item_type == "connection":
            column_name = "TABLE_SCHEMA"
            children_item_type = "schema"
        elif self.item_type == "schema":
            column_name = "TABLE_NAME"
            children_item_type = "table"
            schema_filter = f"AND TABLE_SCHEMA ILIKE {quote_literal(self.clean_name)}"
        elif self.item_type == "table":
            schema_filter = f"AND TABLE_SCHEMA ILIKE {quote_literal(self.parent().clean_name)}"
            table_filter = f"AND TABLE_NAME ILIKE {quote_literal(self.clean_name)}"
            column_name = "COLUMN_NAME"
            children_item_type = "column"
        geo_type_filter = ""
        if self.item_type == "table":
            geo_type_filter = (
                "AND DATA_TYPE in ('GEOGRAPHY', 'GEOMETRY', 'NUMBER', 'TEXT')"
            )
        query = f"""SELECT DISTINCT {column_name}
FROM INFORMATION_SCHEMA.COLUMNS
WHERE table_catalog ILIKE {quote_literal(auth_information["database"])}
{schema_filter}
{table_filter}
{geo_type_filter}
ORDER BY {column_name}"""  # nosec B608 - column_name is a fixed literal; values escaped via quote_literal; filters assembled above with quote_literal

        return auth_information, column_name, children_item_type, query

    def _create_data_item(
        self,
        name: str,
        type: str,
        connection_name: str,
        clean_name: str,
        path: str = None,
        icon_path: str = None,
        geom_type: str = None,
    ) -> "SFDataItem":
        """
        Create a SFDataItem object.

        Parameters:
        - name (str): The name of the data item.
        - type (str): The type of the data item.
        - connection_name (str): The name of the connection.

        Returns:
        - SFDataItem: The created SFDataItem object.
        """
        if icon_path is None:
            icon_path = os.path.join(_IMAGES_DIR, f"{type}.svg")
        item = SFDataItem(
            type=Qgis.BrowserItemType.Field,
            parent=self,
            name=name,
            path=f"{self.path()}/{name}" if path is None else path,
            provider_key=self.providerKey(),
            item_type=type,
            icon_path=icon_path,
            clean_name=clean_name,
            connection_name=connection_name,
            geom_type=geom_type,
        )

        return item

    def handleDoubleClick(self) -> bool:
        """
        Handles the double click event for the data item.

        Returns:
            bool: True if the double click event is handled successfully, False otherwise.
        """
        try:
            if self.item_type == "table_no_geom":
                return self._start_add_attribute_table_layer()
            if self.item_type == "table" and not self.geom_column:
                return False
            if self.item_type == "table":
                return self._start_add_table_layer(extent_mode=False)
            return True
        except Exception as e:
            print(str(e))
            return False

    def _start_add_attribute_table_layer(self) -> bool:
        """Load a table with no geometry column as an attribute-only layer (#105)."""
        schema_data_item = self.parent()
        # table_no_geom items may sit under a "Tables (no geometry)" group.
        if getattr(schema_data_item, "item_type", None) == "table_group":
            schema_data_item = schema_data_item.parent()
        if self.path() in getattr(schema_data_item, "_running_tasks", {}):
            return True

        auth_information = get_auth_information(self.connection_name)
        context_information = {
            "connection_name": self.connection_name,
            "database_name": auth_information["database"],
            "schema_name": schema_data_item.clean_name,
            "table_name": self.clean_name,
            "geom_type": "",
        }

        limit_size = limit_size_for_table(
            context_information=context_information
        )
        table_exceeds_size = check_table_exceeds_size(
            context_information=context_information,
        )
        load_all_rows = False
        if table_exceeds_size:
            choice = get_large_dataset_choice(
                "Attribute table is too large",
                (
                    "The table is too large. Please consider using "
                    '"Execute SQL" to limit the result set.\n\n'
                    f'"Load sample" will load a random sample of {limit_size // 1000} '
                    "thousand rows.\n"
                    '"Load all rows" will load the full dataset '
                    "(this may be slow and memory-intensive)."
                ),
                spatial=False,
            )
            if choice == LargeDatasetChoice.CANCEL:
                return False
            load_all_rows = choice == LargeDatasetChoice.LOAD_ALL

        primary_key = prompt_and_get_primary_key(
            context_information=context_information, data_type=""
        )

        uri = (
            f"{connection_uri_token(self.connection_name)} sql_query= "
            f"schema_name={schema_data_item.clean_name} "
            f"table_name={self.clean_name} srid= "
            f"geom_column= geometry_type= geo_column_type= "
            f"primary_key={primary_key}"
        )
        if load_all_rows:
            uri += " load_all_rows=1"

        layer = QgsVectorLayer(uri, self.clean_name, "snowflakedb")
        if not layer.isValid():
            # SNOW-3712087: table name is server-controlled; force plain text.
            msg_box = QMessageBox(None)
            msg_box.setIcon(QMessageBox.Icon.Warning)
            msg_box.setWindowTitle("Could not load attribute table")
            msg_box.setTextFormat(Qt.TextFormat.PlainText)
            msg_box.setText(
                f"Failed to load table '{self.clean_name}' as a Snowflake layer."
            )
            msg_box.exec()
            return False
        QgsProject.instance().addMapLayer(layer)
        zoom_canvas_to_layer(layer)
        return True

    def _start_add_table_layer(
        self,
        extent_mode: bool = False,
        window: typing.Optional[dict] = None,
        topo_settings: typing.Optional[dict] = None,
    ) -> bool:
        """Queue SFConvertColumnToLayerTask for this table item.

        Args:
            extent_mode: When True, the layer URI includes extent_mode=1 so
                each render fetches only features inside the map extent (#106).
            window: Optional time-window / equipment / survey-date filter
                stored in the layer URI (mine maps).
            topo_settings: Optional topo-line layer settings.
        """
        schema_data_item = self.parent()
        if self.path() in schema_data_item._running_tasks:
            return True

        auth_information = get_auth_information(self.connection_name)
        context_information = {
            "connection_name": self.connection_name,
            "database_name": auth_information["database"],
            "schema_name": schema_data_item.clean_name,
            "table_name": self.clean_name,
            "geo_column": self.geom_column,
            "geom_type": self.geom_type,
        }

        load_all_rows = False
        effective_extent_mode = extent_mode
        # Map-extent loading already caps per-request fetches; skip the
        # whole-table sample/load-all prompt.
        if not effective_extent_mode:
            limit_size = limit_size_for_table(
                context_information=context_information
            )
            table_exceeds_size = check_table_exceeds_size(
                context_information=context_information,
            )
            if table_exceeds_size:
                # Oversized H3 tables flicker/feel slow under random SAMPLE;
                # default them to map-extent loading instead of the dialog.
                if self.geom_type in H3_COLUMN_TYPES:
                    effective_extent_mode = True
                    QgsMessageLog.logMessage(
                        f"H3 table {self.clean_name} exceeds the "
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
                        effective_extent_mode = True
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
            context_information=context_information, data_type=self.geom_type
        )

        schema_data_item._running_tasks[self.path()] = True
        snowflake_covert_column_to_layer_task = SFConvertColumnToLayerTask(
            context_information=context_information,
            path=self.path(),
            load_all_rows=load_all_rows,
            extent_mode=effective_extent_mode,
            window=window,
            topo_settings=topo_settings,
        )
        snowflake_covert_column_to_layer_task.on_handle_error.connect(
            slot=on_handle_error
        )
        snowflake_covert_column_to_layer_task.on_handle_warning.connect(
            slot=on_handle_warning
        )
        snowflake_covert_column_to_layer_task.on_handle_finished.connect(
            slot=self.on_handle_finished
        )
        QgsApplication.taskManager().addTask(
            task=snowflake_covert_column_to_layer_task
        )
        return True

    def on_handle_finished(self, path: str) -> None:
        """
        Handles the completion of the task.

        Parameters:
        - path (str): The path of the task.

        Returns:
        - None
        """
        schema_data_item = self.parent()
        del schema_data_item._running_tasks[path]

    def actions(self, parent: QWidget) -> typing.List[QAction]:
        """
        Generates a list of QAction objects based on the item type.

        Args:
            parent (QWidget): The parent widget.

        Returns:
            typing.List[QAction]: A list of QAction objects.

        Raises:
            Exception: If there is an error creating the actions.

        """
        try:
            # Create a list to hold actions
            action_list: typing.List[QAction] = []

            # # Create another action
            self.refresh_action = QAction("Refresh", None)
            self.refresh_action.triggered.connect(self.on_refresh_action_triggered)
            action_list.append(self.refresh_action)

            if self.item_type == "schema":
                self.new_table_action = QAction("New Table...", None)
                self.new_table_action.triggered.connect(
                    self.on_new_table_action_triggered
                )
                action_list.append(self.new_table_action)

            if self.item_type == "connection":
                self.edit_connection_action = QAction("Edit Connection", None)
                self.edit_connection_action.triggered.connect(
                    self.on_edit_connection_action_triggered
                )
                action_list.append(self.edit_connection_action)

                self.remove_connection_action = QAction("Remove Connection", None)
                self.remove_connection_action.triggered.connect(
                    self.on_remove_connection_action_triggered
                )
                action_list.append(self.remove_connection_action)

                self.new_schema_action = QAction("New Schema...", None)
                self.new_schema_action.triggered.connect(
                    self.on_new_schema_action_triggered
                )
                action_list.append(self.new_schema_action)

            if self.item_type != "root":
                self.execute_sql_action = QAction("Execute SQL...", None)
                self.execute_sql_action.triggered.connect(
                    self.on_execute_sql_action_triggered
                )
                action_list.append(self.execute_sql_action)

            if self.item_type == "table" and self.geom_column:
                self.extent_mode_action = QAction(
                    "Add with map-extent loading", None
                )
                self.extent_mode_action.triggered.connect(
                    self.on_add_with_extent_mode_triggered
                )
                action_list.append(self.extent_mode_action)

                self.spatial_filter_action = QAction(
                    "Download with spatial filter…", None
                )
                self.spatial_filter_action.triggered.connect(
                    self.on_download_with_spatial_filter_triggered
                )
                action_list.append(self.spatial_filter_action)

            if self.item_type == "imagery":
                add_action = QAction("Add imagery…", None)
                add_action.triggered.connect(self.on_add_imagery_triggered)
                action_list.append(add_action)
                add_all = QAction("Add all dates to map", None)
                add_all.triggered.connect(self.on_add_all_imagery_triggered)
                action_list.append(add_all)
                refresh = QAction("Refresh", None)
                refresh.triggered.connect(self.on_refresh_action_triggered)
                action_list.append(refresh)

            if self.item_type == "imagery_entry":
                add_one = QAction("Add to map", None)
                add_one.triggered.connect(self.on_add_imagery_entry_triggered)
                action_list.append(add_one)
                remove = QAction("Remove from catalog", None)
                remove.triggered.connect(self.on_remove_imagery_entry_triggered)
                action_list.append(remove)

            if self.item_type == "root":
                self.new_connection_action = QAction("New Connection", None)
                self.new_connection_action.triggered.connect(
                    self.on_new_connection_action_triggered
                )
                action_list.append(self.new_connection_action)

            return action_list
        except Exception as e:
            QMessageBox.information(
                None,
                "Data Item Actions Creation Error",
                f"SFDataItem - Data item actions creation failed.\n\nExtended error information:\n{str(e)}",
            )

    def _window_context(self) -> dict:
        schema_data_item = self.parent()
        auth_information = get_auth_information(self.connection_name)
        return {
            "connection_name": self.connection_name,
            "database_name": auth_information["database"],
            "schema_name": schema_data_item.clean_name,
            "table_name": self.clean_name,
            "geo_column": self.geom_column,
            "geom_type": self.geom_type,
        }


    def _append_imagery_folder(self, children: typing.List["SFDataItem"]) -> None:
        """Insert a Browser "Imagery" node under a connection (mine grids on)."""
        item = self._create_data_item(
            name="Imagery",
            type="imagery",
            connection_name=self.connection_name,
            clean_name="Imagery",
            path=f"{self.path()}/Imagery",
            icon_path=os.path.join(_IMAGES_DIR, "schema.svg"),
        )
        children.insert(0, item)

    def create_imagery_item(self, children: typing.List["SFDataItem"]) -> None:
        from ..local_grid.imagery.settings import get_catalog

        for entry in get_catalog(self.connection_name):
            children.append(
                self._create_data_item(
                    name=entry.label(),
                    type="imagery_entry",
                    connection_name=self.connection_name,
                    clean_name=entry.id,
                    path=f"{self.path()}/{entry.id}",
                    icon_path=os.path.join(_IMAGES_DIR, "table.svg"),
                )
            )

    def _ask_window_options(self) -> typing.Optional[dict]:
        """Show the window dialog for tables with a timestamp/date column.

        Returns the chosen options, ``{"mode": "plain"}`` when no dialog is
        needed, or ``None`` when the user cancels.
        """
        from ..dialogs.sf_window_dialog import MODE_PLAIN, SFWindowDialog

        try:
            columns = list_table_columns(self._window_context())
        except Exception as e:
            QgsMessageLog.logMessage(
                f"Could not list columns for window options: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
            return {"mode": MODE_PLAIN}
        groups = classify_columns(columns)
        if not (groups["time"] or groups["date"]):
            return {"mode": MODE_PLAIN}
        dialog = SFWindowDialog(columns, self.geom_type, None)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.options()

    def _start_window_cache(self, options: dict) -> None:
        task = SFWindowCacheTask(
            self._window_context(),
            options["window"],
            refresh=bool(options.get("refresh")),
        )
        task.on_handle_error.connect(on_handle_error)
        QgsApplication.taskManager().addTask(task)

    def _start_binned_layer(self, options: dict) -> None:
        from ..local_grid.agent.style_apply import apply_style_spec

        context = self._window_context()
        srid = get_srid_from_table_geo_column(
            geo_column_name=self.geom_column,
            table_name=self.clean_name,
            context_information=context,
        )
        bin_size = options["bin_size"]
        query = build_binning_sql(
            qualified_table_name(
                context["database_name"], context["schema_name"], self.clean_name
            ),
            self.geom_column,
            bin_size,
            int(srid or 0),
            options["window"],
        )
        task = SFConvertSQLQueryToLayerTask(
            query=query,
            layer_name=f"{self.clean_name} bins {bin_size:g}",
            context_information={
                "connection_name": self.connection_name,
                "schema_name": context["schema_name"],
                "geo_column_name": "CELL",
                "geo_column_type_is_h3": False,
                "h3_sf_col_type": None,
            },
        )
        task.on_layers_added.connect(
            lambda layers: [
                apply_style_spec(
                    layer,
                    {
                        "mode": "graduated",
                        "field": "PING_COUNT",
                        "classes": 5,
                        "ramp": "viridis",
                    },
                )
                for layer in layers
            ]
        )
        QgsApplication.taskManager().addTask(task)


    def on_add_imagery_triggered(self) -> None:
        from ..dialogs.sf_imagery_dialog import SFImageryDialog
        from ..local_grid.imagery.add_layer import add_imagery_item
        from ..local_grid.imagery.settings import upsert_item

        dialog = SFImageryDialog(self.connection_name, None)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        item = dialog.item()
        if item is None:
            return
        upsert_item(self.connection_name, item)
        try:
            add_imagery_item(item, message_bar=None)
        except Exception as e:
            QMessageBox.warning(
                None, "Add imagery", f"Catalog entry saved, but the layer failed:\n{e}"
            )
        self.refresh()

    def on_add_all_imagery_triggered(self) -> None:
        from ..local_grid.imagery.add_layer import add_imagery_item
        from ..local_grid.imagery.settings import get_catalog

        errors = []
        for entry in get_catalog(self.connection_name):
            try:
                add_imagery_item(entry, message_bar=None)
            except Exception as e:
                errors.append(f"{entry.label()}: {e}")
        if errors:
            QMessageBox.warning(
                None, "Add imagery", "Some layers failed:\n" + "\n".join(errors)
            )

    def on_add_imagery_entry_triggered(self) -> None:
        from ..local_grid.imagery.add_layer import add_imagery_item
        from ..local_grid.imagery.settings import find_item

        entry = find_item(self.connection_name, self.clean_name)
        if entry is None:
            QMessageBox.warning(None, "Add imagery", "Catalog entry not found.")
            return
        try:
            add_imagery_item(entry, message_bar=None)
        except Exception as e:
            QMessageBox.warning(None, "Add imagery", str(e))

    def on_remove_imagery_entry_triggered(self) -> None:
        from ..local_grid.imagery.settings import remove_item

        remove_item(self.connection_name, self.clean_name)
        parent = self.parent()
        if parent is not None:
            parent.refresh()

    def on_add_with_extent_mode_triggered(self) -> None:
        """Add this table as a layer that loads features by map extent (#106)."""
        from ..dialogs.sf_window_dialog import MODE_BINS, MODE_CACHE

        try:
            options = self._ask_window_options()
            if options is None:
                return
            if options["mode"] == MODE_CACHE:
                self._start_window_cache(options)
            elif options["mode"] == MODE_BINS:
                self._start_binned_layer(options)
            else:
                self._start_add_table_layer(
                    extent_mode=True,
                    window=options.get("window"),
                    topo_settings=options.get("topo"),
                )
        except Exception as e:
            QMessageBox.information(
                None,
                "Add with map-extent loading failed",
                f"Could not add the layer.\n\nExtended error information:\n{str(e)}",
            )

    def on_download_with_spatial_filter_triggered(self) -> None:
        """Open the spatial filter dialog and load the resulting SQL as a layer."""
        try:
            schema_data_item = self.parent()
            auth_information = get_auth_information(self.connection_name)
            geo_column_type = (self.geom_type or "GEOGRAPHY").upper()
            srid = 4326
            if geo_column_type == "GEOMETRY":
                # SRID 0 is a local Cartesian grid, not "unknown, assume 4326".
                try:
                    srid = (
                        get_srid_from_table_geo_column(
                            geo_column_name=self.geom_column,
                            table_name=self.clean_name,
                            context_information={
                                "connection_name": self.connection_name,
                                "database_name": auth_information["database"],
                                "schema_name": schema_data_item.clean_name,
                                "table_name": self.clean_name,
                                "geo_column": self.geom_column,
                            },
                        )
                        or 0
                    )
                except Exception:
                    srid = 0

            dialog = SFSpatialFilterDialog(
                connection_name=self.connection_name,
                schema=schema_data_item.clean_name,
                table=self.clean_name,
                geo_column=self.geom_column,
                parent=None,
                geo_column_type=geo_column_type,
                srid=srid,
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return

            params = dialog.get_parameters()
            context_information = {
                "connection_name": self.connection_name,
                "database_name": auth_information["database"],
                "schema_name": schema_data_item.clean_name,
                "table_name": self.clean_name,
                "geo_column": self.geom_column,
                "geo_column_name": self.geom_column,
                "geom_type": self.geom_type,
                "geo_column_type_is_h3": geo_column_type in ("NUMBER", "TEXT"),
                "h3_sf_col_type": self.geom_type,
            }
            context_information["primary_key"] = prompt_and_get_primary_key(
                context_information=context_information,
                data_type=self.geom_type,
            )

            task = SFConvertSQLQueryToLayerTask(
                query=params["sql"],
                layer_name=f"{self.clean_name}_filtered",
                context_information=context_information,
                zoom_on_success=True,
            )
            task.on_handle_error.connect(self._on_spatial_filter_message)
            QgsApplication.taskManager().addTask(task)
        except Exception as e:
            self._on_spatial_filter_message(
                "Download with spatial filter failed",
                f"Could not start the filtered download.\n\nExtended error information:\n{str(e)}",
            )

    def _on_spatial_filter_message(self, title: str, message: str) -> None:
        """Push cancel/empty/failure feedback to the message bar (plain text)."""
        try:
            from qgis.utils import iface

            if iface is not None:
                iface.messageBar().pushMessage(
                    title,
                    message.replace("\n", " "),
                    level=Qgis.MessageLevel.Warning,
                    duration=8,
                )
                return
        except Exception:  # nosec B110 - message bar is best-effort; fall through to on_handle_error
            pass
        on_handle_error(title, message)

    def on_execute_sql_action_triggered(self) -> None:
        """
        Opens a dialog for executing SQL queries on the Snowflake database.
        The dialog allows the user to enter the SQL query to be executed on the Snowflake database.
        After the user enters the SQL query and confirms, the query is executed and the connections are handled accordingly.
        """
        from ..dialogs.sf_sql_query_dialog import SFSQLQueryDialog

        path_splitted = self.path().split("/")
        context_information = {
            "connection_name": path_splitted[2] if len(path_splitted) > 2 else None,
        }

        if len(path_splitted) > 3:
            context_information["schema_name"] = path_splitted[3]
        if len(path_splitted) > 4:
            context_information["table_name"] = path_splitted[4]

        sf_sql_query_dialog = SFSQLQueryDialog(
            context_information=context_information,
            parent=None,
        )
        sf_sql_query_dialog.update_connections_signal.connect(
            self.on_update_connections_handle
        )
        sf_sql_query_dialog.exec()

    def on_new_schema_action_triggered(self) -> None:
        """
        Opens a dialog for creating a new schema in the Snowflake database.
        The dialog allows the user to enter the necessary information for creating a new schema in the Snowflake database.
        After the user enters the schema details and confirms, the schema is created and the connections are handled accordingly.
        """
        from ..dialogs.sf_new_schema_dialog import SFNewSchemaDialog

        sf_connection_string_dialog = SFNewSchemaDialog(self.connection_name, None)
        sf_connection_string_dialog.update_connections_signal.connect(
            self.on_update_connections_handle
        )
        sf_connection_string_dialog.exec()

    def on_new_table_action_triggered(self) -> None:
        """
        Opens a dialog for creating a new table in the Snowflake database.
        The dialog allows the user to enter the necessary information for creating a new table in the Snowflake database.
        After the user enters the table details and confirms, the table is created and the connections are handled accordingly.
        """
        from ..dialogs.sf_new_table_dialog import SFNewTableDialog

        sf_connection_string_dialog = SFNewTableDialog(
            self.clean_name, self.connection_name, None
        )
        sf_connection_string_dialog.update_connections_signal.connect(
            self.on_update_connections_handle
        )
        sf_connection_string_dialog.exec()

    def on_new_connection_action_triggered(self) -> None:
        """
        Opens a dialog for creating a new Snowflake connection string.
        The dialog allows the user to enter the necessary information for establishing a connection to a Snowflake database.
        After the user enters the connection details and confirms, the connection string is updated and the connections are handled accordingly.
        """
        sf_connection_string_dialog = SFConnectionStringDialog(parent=None)
        sf_connection_string_dialog.update_connections_signal.connect(
            self.on_update_connections_handle
        )
        sf_connection_string_dialog.exec()

    def on_edit_connection_action_triggered(self) -> None:
        """
        Opens a dialog window for editing the connection settings.

        This method creates an instance of the SFConnectionStringDialog class and sets the parent to None.
        It passes the connection name as a parameter to the dialog window.
        The authentication information is retrieved using the get_authentification_information function.

        The connection type is set in the dialog window based on the value retrieved from the authentication information.
        The name, warehouse, account, and database fields in the dialog window are populated with the corresponding values from the authentication information.

        The username and password fields in the dialog window are set using the setUsername and setPassword methods of the mAuthSettings object.

        The update_connections_signal signal is connected to the on_update_connections_handle method.

        Finally, the dialog window is executed.
        """

        sf_connection_string_dialog_window = SFConnectionStringDialog(
            parent=None, connection_name=self.clean_name
        )
        auth_information = get_authentification_information(
            self.settings, self.clean_name
        )

        index = sf_connection_string_dialog_window.cbxConnectionType.findText(
            auth_information["connection_type"]
        )
        if index != -1:
            sf_connection_string_dialog_window.cbxConnectionType.setCurrentIndex(index)

        sf_connection_string_dialog_window.txtName.setText(self.clean_name)
        sf_connection_string_dialog_window.txtWarehouse.setText(
            auth_information["warehouse"]
        )
        sf_connection_string_dialog_window.txtAccount.setText(
            auth_information["account"]
        )
        sf_connection_string_dialog_window.txtDatabase.setText(
            auth_information["database"]
        )
        if "role" in auth_information:
            sf_connection_string_dialog_window.txtRole.setText(auth_information["role"])

        if auth_information["password_encrypted"]:
            m_auth_settings_tab_widget: QTabWidget = (
                sf_connection_string_dialog_window.mAuthSettings.findChild(QTabWidget)
            )
            if m_auth_settings_tab_widget:
                m_auth_settings_tab_widget.setCurrentIndex(0)

            m_auth_settings_combo_box: QComboBox = (
                sf_connection_string_dialog_window.mAuthSettings.findChild(QComboBox)
            )

            auth_method_config = get_auth_method_config(auth_information["config_id"])

            for i in range(m_auth_settings_combo_box.count()):
                m_auth_settings_combo_box.setCurrentIndex(i)
                if m_auth_settings_combo_box.currentText() == auth_method_config.name():
                    break
        else:
            sf_connection_string_dialog_window.mAuthSettings.setUsername(
                auth_information["username"]
            )
            sf_connection_string_dialog_window.mAuthSettings.setPassword(
                auth_information["password"]
            )
        sf_connection_string_dialog_window.update_connections_signal.connect(
            self.on_update_connections_handle
        )
        sf_connection_string_dialog_window.exec()

    def on_update_connections_handle(self) -> None:
        """
        Handle the update of connections.

        If the item type is "root", refresh the item.
        If the item type is "connection", refresh the parent item.
        """
        if self.item_type == "root":
            self.refresh_internal()
        if self.item_type == "connection":
            self.parent().refresh()

    def on_remove_connection_action_triggered(self) -> None:
        """
        Removes the connection associated with the data item.

        This method removes the connection from the settings and refreshes the parent widget.

        Returns:
            None
        """
        remove_connection(self.settings, self.clean_name)
        self.parent().refresh()

    def on_refresh_action_triggered(self) -> None:
        """
        Refreshes the data item.
        """
        self.refresh_internal()
        layers = QgsProject.instance().mapLayers().values()
        for layer in layers:
            layer: QgsVectorLayer
            source_as_dict = decodeUri(layer.source())
            connection_name, schema_name, table_name = get_path_nodes(self.path())

            if "connection_name" not in source_as_dict:
                continue

            if table_name is not None:
                if (
                    source_as_dict.get("connection_name") == connection_name
                    and source_as_dict.get("schema_name") == schema_name
                    and source_as_dict.get("table_name") == table_name
                ):
                    self.refresh_data_provider(layer)
            elif schema_name is not None:
                if (
                    source_as_dict.get("connection_name") == connection_name
                    and source_as_dict.get("schema_name") == schema_name
                ):
                    self.refresh_data_provider(layer)
            elif connection_name is not None:
                if source_as_dict.get("connection_name") == connection_name:
                    self.refresh_data_provider(layer)

    def refresh_data_provider(self, layer: QgsVectorLayer) -> None:
        """
        Refreshes the data provider for the given QgsVectorLayer.

        This method reloads the data from the data provider, reloads the layer,
        and triggers a repaint of the layer to ensure that the latest data is displayed.

        Args:
            layer (QgsVectorLayer): The vector layer whose data provider needs to be refreshed.
        """
        layer.dataProvider().reloadData()
        layer.reload()
        layer.triggerRepaint()

    def on_message_handler(self, title: str, message: str) -> None:
        """
        Handle the message by displaying it in a QMessageBox.

        Parameters:
        - title (str): The title of the message box.
        - message (str): The message to be displayed.

        Returns:
        - None
        """
        QMessageBox.information(None, title, message)

    def refresh_internal(self) -> None:
        """
        Refreshes the data item.
        """
        try:
            connection_manager: SFConnectionManager = SFConnectionManager.get_instance()
            if self.item_type != "root":
                connection_manager.reconnect(self.connection_name)

            super().refresh()
        except Exception as e:
            QMessageBox.information(
                None,
                "Data Item Actions Refresh Error",
                f"SFDataItem - refresh failed.\n\nExtended error information:\n{str(e)}",
            )
