"""Fetch one time window and cache it locally as an indexed GeoPackage.

The warehouse is queried once per window (worker thread, plain Python rows);
the GeoPackage is written and added to the project on the main thread with
temporal properties so the core Temporal Controller can step through it.
A later request for the same window re-uses the file without a query.
"""

from __future__ import annotations

import os
import threading
import typing

from qgis.core import QgsProject, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from ..helpers.data_base import (
    get_geo_column_type,
    get_srid_from_table_geo_column,
    get_type_from_table_geo_column,
)
from ..helpers.limits import DEFAULT_ROW_LIMIT
from ..helpers.map_zoom import zoom_canvas_to_layers
from ..helpers.mappings import (
    SNOWFLAKE_METADATA_TYPE_CODE_DICT,
    mapping_multi_single_to_geometry_type,
)
from ..helpers.sql import qualified_table_name
from ..helpers.utils import ensure_auth_master_password
from ..local_grid.large_data.window import (
    cache_file_name,
    cache_select_sql,
    normalize_window,
    window_cache_key,
)
from ..local_grid.large_data.window_cache import (
    build_memory_layer,
    cache_directory,
    open_cached_layer,
    write_geopackage,
)
from ..managers.sf_connection_manager import SFConnectionManager, build_op_tag


class SFWindowCacheTask(QgsTask):
    on_handle_error = pyqtSignal(str, str)
    on_layers_added = pyqtSignal(list)

    def __init__(
        self,
        context_information: dict,
        window: dict,
        refresh: bool = False,
    ) -> None:
        super().__init__(
            f"Snowflake cache window {context_information['table_name']}",
            QgsTask.Flag.CanCancel,
        )
        self.context_information = context_information
        self.connection_name = context_information["connection_name"]
        self.schema = context_information["schema_name"]
        self.table = context_information["table_name"]
        self.column = context_information["geo_column"]
        self.window = normalize_window(window)
        self.refresh = refresh
        self._run_thread_id: typing.Optional[int] = None
        self._error = ""
        self._cancelled = False
        # (layer_name, path, geometry_type, srid, columns, rows)
        self._payloads: list = []
        ensure_auth_master_password()

    def cancel(self) -> None:
        self._cancelled = True
        if self._run_thread_id is not None:
            SFConnectionManager.get_instance().cancel_pending_on_thread(
                self._run_thread_id
            )
        super().cancel()

    # --- worker thread --------------------------------------------------

    def run(self) -> bool:
        try:
            self._run_thread_id = threading.get_ident()
            ctx = self.context_information
            geo_type = get_geo_column_type(
                geo_column_name=self.column, context_information=ctx
            )
            if geo_type != "GEOMETRY":
                self._error = "Local window caching supports GEOMETRY columns only."
                return False
            srid = get_srid_from_table_geo_column(
                geo_column_name=self.column,
                table_name=self.table,
                context_information=ctx,
            )
            geometry_types = get_type_from_table_geo_column(
                geo_column_name=self.column,
                table_name=self.table,
                context_information=ctx,
            )
            from_clause = qualified_table_name(
                ctx["database_name"], self.schema, self.table
            )
            directory = cache_directory()
            for geometry_type in geometry_types:
                if self.isCanceled():
                    return False
                key = window_cache_key(
                    self.connection_name,
                    self.schema,
                    self.table,
                    self.column,
                    geometry_type,
                    self.window,
                )
                path = os.path.join(directory, cache_file_name(self.table, key))
                name = (
                    self.table
                    if len(geometry_types) == 1
                    else f"{self.table}_{geometry_type}"
                )
                if os.path.exists(path) and not self.refresh:
                    self._payloads.append((name, path, geometry_type, srid, None, None))
                    continue
                columns, rows = self._fetch(
                    from_clause, geometry_type, len(geometry_types) == 1
                )
                self._payloads.append((name, path, geometry_type, srid, columns, rows))
            return True
        except Exception as e:
            self._error = str(e)
            return False

    def _fetch(self, from_clause: str, geometry_type: str, single_family: bool):
        types: typing.List[str] = []
        if not single_family:
            types = [geometry_type]
            partner = mapping_multi_single_to_geometry_type.get(geometry_type)
            if partner:
                types.append(partner)
        sql = cache_select_sql(
            from_clause, self.column, self.window, DEFAULT_ROW_LIMIT, types
        )
        cursor = SFConnectionManager.get_instance().execute_query(
            connection_name=self.connection_name,
            query=sql,
            context_information=self.context_information,
            op_tag=build_op_tag(
                "window_cache",
                connection_name=self.connection_name,
                schema=self.schema,
                table=self.table,
            ),
        )
        try:
            columns = []
            for desc in cursor.description:
                meta = SNOWFLAKE_METADATA_TYPE_CODE_DICT.get(desc[1], {})
                columns.append((desc[0], desc[1], desc[5] if len(desc) > 5 else None, meta))
            return columns, cursor.fetchall()
        finally:
            cursor.close()

    # --- main thread ----------------------------------------------------

    def finished(self, result: bool) -> None:
        if not result:
            if self._error and not self._cancelled:
                self.on_handle_error.emit("Window cache failed", self._error)
            return
        added = []
        try:
            for name, path, geometry_type, srid, columns, rows in self._payloads:
                if columns is not None:
                    memory = build_memory_layer(
                        self.connection_name, name, geometry_type, srid, columns, rows
                    )
                    write_geopackage(memory, path, name)
                label = f"{name} [{self.window.get('start')}]"
                layer = open_cached_layer(
                    self.connection_name, path, name, label, srid, self.window
                )
                QgsProject.instance().addMapLayer(layer)
                added.append(layer)
        except Exception as e:
            self.on_handle_error.emit("Window cache failed", str(e))
            return
        if added:
            zoom_canvas_to_layers(added)
            self.on_layers_added.emit(added)
