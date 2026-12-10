# -*- coding: utf-8 -*-

"""
/***************************************************************************
 Snowflake Connector for QGIS
 This package includes the Snowflake Connector for QGIS.
                              -------------------
        begin                : 2024-08-07
        copyright            : (C) 2024 by Snowflake
        email                : erick.cuberojimenez@snowflake.com
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is licensed under the MIT License. You may use, modify,  *
 *   and distribute it under the terms specified in the license.           *
 *                                                                         *
 *   MIT License                                                           *
 *                                                                         *
 *   Permission is hereby granted, free of charge, to any person obtaining *
 *   a copy of this software and associated documentation files (the       *
 *   "Software"), to deal in the Software without restriction, including   *
 *   without limitation the rights to use, copy, modify, merge, publish,   *
 *   distribute, sublicense, and/or sell copies of the Software, and to    *
 *   permit persons to whom the Software is furnished to do so, subject    *
 *   to the following conditions:                                          *
 *                                                                         *
 *   The above copyright notice and this permission notice shall be        *
 *   included in all copies or substantial portions of the Software.       *
 *                                                                         *
 *   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,       *
 *   EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF    *
 *   MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.*
 *   IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY  *
 *   CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,  *
 *   TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE     *
 *   SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.                *
 *                                                                         *
 ***************************************************************************/
"""

__author__ = "Snowflake Inc."
__date__ = "2024-08-07"
__copyright__ = "(C) 2024 by Snowflake"

__revision__ = "$Format:%H$"

import os
import threading

from qgis.core import (
    Qgis,
    QgsMessageLog,
    QgsApplication,
    QgsProject,
    QgsProviderRegistry,
)
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox

from .providers.sf_metadata_provider import SFMetadataProvider
from .qgis_snowflake_connector_provider import QGISSnowflakeConnectorProvider
from .providers.sf_data_item_provider import SFDataItemProvider
from .providers.sf_source_select_provider import SFSourceSelectProvider
from .sf_locator_filter import SFLocatorFilter
from .sf_expression_functions import register_sf_functions, unregister_sf_functions
from .helpers.toolbar import (
    connection_context_from_layer,
    selected_snowflake_layers,
    toggle_extent_mode_uri,
    uri_has_extent_mode,
)
from .helpers.utils import ensure_auth_master_password, get_connection_child_groups

from .local_grid import crs_resolver as local_grid_crs
from .local_grid.project_crs import handle_layers_added
from .local_grid.sharing.load_tracker import ProjectLoadTracker

from qgis.gui import QgsGui

_PLUGIN_DIR = os.path.dirname(__file__)
_ICON_PATH = os.path.join(_PLUGIN_DIR, "icon.png")
_TOOLBAR_ICONS_DIR = os.path.join(_PLUGIN_DIR, "ui", "images", "toolbar")


def get_plugin_version():
    """Read the plugin version from metadata.txt (fallback: 0.0.0)."""
    import configparser

    meta_path = os.path.join(os.path.dirname(__file__), "metadata.txt")
    cfg = configparser.ConfigParser()
    cfg.read(meta_path)
    return cfg.get("general", "version", fallback="0.0.0")


class QGISSnowflakeConnectorPlugin(object):
    def __init__(self):
        self.provider = None
        self.locator_filter = None
        self.toolbar = None
        self.menu = None
        self.actions = []
        self.agent_action = None
        self.agent_dock = None
        self._load_tracker = None
        self.mine_map_actions = []

    def initProcessing(self):
        self.provider = QGISSnowflakeConnectorProvider()
        QgsApplication.processingRegistry().addProvider(self.provider)

        self.tm = QgsApplication.taskManager()
        self.sf_source_select_provider = SFSourceSelectProvider("mssp")
        QgsGui.sourceSelectProviderRegistry().addProvider(
            self.sf_source_select_provider
        )

        self.sf_data_item_provider = SFDataItemProvider("dipk", "Snowflake")
        QgsApplication.dataItemProviderRegistry().addProvider(
            self.sf_data_item_provider
        )

        self._register_vector_provider()

    def _register_vector_provider(self):
        """Register the Snowflake vector data provider, detecting a stale
        registration left by a previous plugin version.

        QGIS registers a vector provider once per process and offers no way to
        unregister it, so an in-place upgrade cannot replace the running
        provider code. When that happens the previously registered provider is
        still serving layers with the OLD code; the user must restart QGIS to
        finish the upgrade. Detect this and warn instead of silently running
        stale code.
        """
        registry = QgsProviderRegistry.instance()
        current_version = get_plugin_version()

        existing = registry.providerMetadata("snowflakedb")
        if existing is not None:
            existing_version = getattr(existing, "plugin_version", None)
            # Warn on any version mismatch. An unmarked (None) provider was
            # registered by a release that predates version tracking (<= 1.0.25),
            # so it is still an older provider running stale code after an
            # in-place upgrade. Only a positive same-version match is a benign
            # same-version plugin reload.
            if existing_version != current_version:
                existing_label = existing_version or "an earlier version"
                QgsMessageLog.logMessage(
                    "A previous version of the Snowflake vector provider "
                    f"({existing_label}) is still registered and cannot be "
                    f"replaced by the installed version {current_version} while "
                    "QGIS is running. Please restart QGIS to finish the "
                    "upgrade.",
                    "Snowflake Plugin",
                    Qgis.MessageLevel.Warning,
                )
            else:
                QgsMessageLog.logMessage(
                    f"Snowflake vector provider already registered "
                    f"(version {existing_version or 'unknown'}).",
                    "Snowflake Plugin",
                    Qgis.MessageLevel.Info,
                )
            return

        sf_metadata_provider = SFMetadataProvider(current_version)
        registry.registerProvider(sf_metadata_provider)
        QgsMessageLog.logMessage(
            f"Snowflake vector provider {current_version} registered.",
            "Snowflake Plugin",
            Qgis.MessageLevel.Info,
        )

    def _check_for_updates(self):
        """Check GitHub for a newer plugin release in a background thread."""
        try:
            import urllib.request
            import json

            local_version = get_plugin_version()

            url = (
                "https://api.github.com/repos/"
                "snowflakedb/qgis-snowflake-connector/releases/latest"
            )
            # Defence-in-depth: the URL is a hardcoded constant, but validate
            # scheme/host explicitly before opening it to satisfy static
            # analysers (bandit B310) and protect against future refactors.
            from urllib.parse import urlparse

            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.netloc != "api.github.com":
                return
            req = urllib.request.Request(
                url, headers={"Accept": "application/vnd.github.v3+json"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:  # nosec B310 - scheme/host validated to https://api.github.com above
                data = json.loads(resp.read().decode())
            remote_tag = data.get("tag_name", "").lstrip("v")
            if not remote_tag:
                return

            from packaging.version import Version

            if Version(remote_tag) > Version(local_version):
                QgsMessageLog.logMessage(
                    f"Snowflake Connector update available: "
                    f"{local_version} -> {remote_tag}. "
                    f"Download from {data.get('html_url', '')}",
                    "Snowflake Plugin",
                    Qgis.MessageLevel.Info,
                )
        except Exception:  # nosec B110 - update check runs in a daemon thread during plugin init; never block QGIS startup on network or version-parse errors
            pass

    def initGui(self):
        self.initProcessing()

        self.locator_filter = SFLocatorFilter()
        self.iface = None
        try:
            from qgis.utils import iface
            if iface:
                iface.registerLocatorFilter(self.locator_filter)
                self.iface = iface
        except Exception:  # nosec B110 - locator filter is optional; missing iface or registration failure must not prevent plugin init
            pass

        if self.iface is not None:
            self._init_toolbar()
            self._init_local_grid()

        register_sf_functions()
        # Unlock the auth-DB master password on the GUI thread so later
        # QgsTask workers never hit QgsAuthManager while the Keychain prompt
        # is still pending (that combination deadlocks QGIS on macOS).
        ensure_auth_master_password()

        threading.Thread(
            target=self._check_for_updates, daemon=True
        ).start()

    def _init_toolbar(self):
        """Create the Snowflake toolbar and Plugins submenu."""
        self.menu = self.iface.pluginMenu().addMenu(
            QIcon(_ICON_PATH), "Snowflake"
        )
        self.toolbar = self.iface.addToolBar("Snowflake")
        self.toolbar.setObjectName("SnowflakeConnectorToolbar")

        action_specs = [
            ("Execute SQL...", "execute_sql.svg", self.on_execute_sql, None),
            ("Reload from Snowflake", "reload.svg", self.on_reload_from_snowflake, None),
            (
                "Toggle map-extent loading",
                "extent_mode.svg",
                self.on_toggle_extent_mode,
                "Toggle map-extent loading — fetch only the visible map area "
                "(recommended for large tables)",
            ),
            ("Ask Snowflake (Cortex)...", "ask_cortex.svg", self.on_ask_snowflake, None),
            ("Map brief (Cortex)...", "map_brief.svg", self.on_map_brief, None),
        ]
        for title, icon_name, slot, tooltip in action_specs:
            icon = QIcon(os.path.join(_TOOLBAR_ICONS_DIR, icon_name))
            action = QAction(icon, title, self.iface.mainWindow())
            if tooltip:
                action.setToolTip(tooltip)
                action.setStatusTip(tooltip)
            action.triggered.connect(slot)
            self.toolbar.addAction(action)
            self.menu.addAction(action)
            self.actions.append(action)

    def _init_local_grid(self):
        """Opt-in mine-grid (local Cartesian CRS) feature: menu flag + project CRS guard."""
        grid_action = QAction(
            "Enable mine grids (local grid)", self.iface.mainWindow()
        )
        grid_action.setCheckable(True)
        grid_action.setChecked(local_grid_crs.is_enabled())
        grid_action.setToolTip(
            "Show the Mine grids section in the connection dialog "
            "(maps a GEOMETRY SRID such as 0 to a local Cartesian CRS)."
        )
        grid_action.toggled.connect(self._on_mine_grids_toggled)
        self.menu.addSeparator()
        self.menu.addAction(grid_action)

        # Agent dock: only offered while mine grids are enabled.
        self.agent_action = QAction(
            QIcon(os.path.join(_TOOLBAR_ICONS_DIR, "agent.svg")),
            "Snowflake Agent...",
            self.iface.mainWindow(),
        )
        self.agent_action.setToolTip(
            "Ask a Snowflake Cortex Agent and add its verified SQL results to the map"
        )
        self.agent_action.setVisible(local_grid_crs.is_enabled())
        self.agent_action.triggered.connect(self.on_toggle_agent_dock)
        self.toolbar.addAction(self.agent_action)
        self.menu.addAction(self.agent_action)
        self.actions.append(self.agent_action)

        # Mine-map presentation (styles, atlas PDFs, templates): menu only.
        for title, tooltip, handler_name in (
            (
                "Apply mine-map style...",
                "Apply a bundled over/under-drill, roads, equipment or topo style",
                "apply_mine_map_style",
            ),
            (
                "Export blast atlas PDF...",
                "Export one PDF per blast id from the Drill and Blast atlas layout",
                "export_blast_atlas",
            ),
            (
                "New mine map from template...",
                "Start a new Drill and Blast project from the bundled template",
                "new_mine_map_from_template",
            ),
            (
                "Sharing setup (shared styles and projects)...",
                "Choose where shared styles and projects live in Snowflake",
                "open_sharing_setup",
            ),
            (
                "Share project template...",
                "Upload the Drill and Blast template or a .qgz file to Snowflake",
                "share_project_template",
            ),
        ):
            action = QAction(title, self.iface.mainWindow())
            action.setToolTip(tooltip)
            action.setVisible(local_grid_crs.is_enabled())
            action.triggered.connect(
                lambda _checked=False, name=handler_name: self._run_mine_map_action(
                    name
                )
            )
            self.menu.addAction(action)
            self.actions.append(action)
            self.mine_map_actions.append(action)

        try:
            from .local_grid.imagery.path_resolver import register_path_handlers

            register_path_handlers()
        except Exception as e:  # nosec B110 - imagery path hooks are optional at init
            QgsMessageLog.logMessage(
                f"Imagery path handlers not registered: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )

        self._set_project_storage(local_grid_crs.is_enabled())
        self._load_tracker = ProjectLoadTracker(QgsProject.instance())
        QgsProject.instance().layersAdded.connect(self._on_layers_added)

    def _set_project_storage(self, enabled: bool) -> None:
        """Project > Open From / Save To > Snowflake exists only with mine grids on."""
        try:
            from .local_grid.sharing import project_storage

            if enabled:
                project_storage.register()
            else:
                project_storage.unregister()
        except Exception as e:  # nosec B110 - sharing is optional at init
            QgsMessageLog.logMessage(
                f"Snowflake project storage not updated: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )

    def _on_mine_grids_toggled(self, enabled: bool) -> None:
        local_grid_crs.set_enabled(enabled)
        self._set_project_storage(enabled)
        self.agent_action.setVisible(enabled)
        for action in self.mine_map_actions:
            action.setVisible(enabled)
        if not enabled and self.agent_dock is not None:
            self.agent_dock.hide()

    def _run_mine_map_action(self, handler_name: str) -> None:
        from .local_grid import mine_maps_ui

        getattr(mine_maps_ui, handler_name)(self.iface)

    def on_toggle_agent_dock(self):
        from qgis.PyQt.QtCore import Qt

        if self.agent_dock is None:
            from .local_grid.agent.dock import SFAgentDock

            self.agent_dock = SFAgentDock(self.iface.mainWindow())
            self.iface.addDockWidget(
                Qt.DockWidgetArea.RightDockWidgetArea, self.agent_dock
            )
            self.agent_dock.show()
            return
        self.agent_dock.setVisible(not self.agent_dock.isVisible())

    def _on_layers_added(self, layers):
        try:
            handle_layers_added(
                layers, QgsProject.instance(), self.iface.messageBar()
            )
        except Exception as e:  # never let the CRS guard break layer loading
            QgsMessageLog.logMessage(
                f"Mine-grid project CRS check failed: {e}",
                "Snowflake Plugin",
                Qgis.MessageLevel.Warning,
            )
        if local_grid_crs.is_enabled():
            from .local_grid.sharing.ui import apply_default_styles

            apply_default_styles(layers, self._load_tracker.loading)

    def _selected_layers(self):
        if self.iface is None:
            return []
        try:
            return list(self.iface.layerTreeView().selectedLayers())
        except Exception:
            return []

    def _context_for_dialogs(self) -> dict:
        """Connection context from the first selected Snowflake layer, or first saved connection."""
        sf_layers = selected_snowflake_layers(self._selected_layers())
        if sf_layers:
            return connection_context_from_layer(sf_layers[0])
        connections = get_connection_child_groups()
        if connections:
            return {"connection_name": connections[0]}
        return {}

    def on_execute_sql(self):
        from .dialogs.sf_sql_query_dialog import SFSQLQueryDialog

        context = self._context_for_dialogs()
        if not context.get("connection_name"):
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Execute SQL",
                "Create a Snowflake connection first (Layer > Data Source Manager > Snowflake).",
            )
            return
        dialog = SFSQLQueryDialog(
            context_information=context,
            parent=self.iface.mainWindow() if self.iface else None,
        )
        dialog.exec()

    def on_reload_from_snowflake(self):
        layers = selected_snowflake_layers(self._selected_layers())
        if not layers:
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Reload from Snowflake",
                "Select one or more Snowflake layers in the layer tree.",
            )
            return
        for layer in layers:
            provider = layer.dataProvider()
            if provider is not None:
                provider.reloadData()
            layer.triggerRepaint()

    def on_toggle_extent_mode(self):
        layers = selected_snowflake_layers(self._selected_layers())
        if not layers:
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Toggle map-extent loading",
                "Select one or more Snowflake layers in the layer tree.",
            )
            return
        enabled_names = []
        disabled_names = []
        for layer in layers:
            provider = layer.dataProvider()
            if provider is None:
                continue
            # Preserve subset filter via dataSourceUri() filter= token (#138).
            old_uri = provider.dataSourceUri()
            was_on = uri_has_extent_mode(old_uri)
            new_uri = toggle_extent_mode_uri(old_uri)
            layer.setDataSource(new_uri, layer.name(), "snowflakedb")
            layer.triggerRepaint()
            if was_on:
                disabled_names.append(layer.name())
            else:
                enabled_names.append(layer.name())
        if self.iface is not None:
            bar = self.iface.messageBar()
            if enabled_names:
                bar.pushMessage(
                    "Map-extent loading on",
                    "Fetching only the visible map area for: "
                    + ", ".join(enabled_names),
                    level=Qgis.MessageLevel.Info,
                    duration=6,
                )
            if disabled_names:
                bar.pushMessage(
                    "Map-extent loading off",
                    "Restored standard loading for: "
                    + ", ".join(disabled_names),
                    level=Qgis.MessageLevel.Info,
                    duration=6,
                )

    def on_ask_snowflake(self):
        try:
            from .dialogs.sf_ask_dialog import SFAskDialog
        except ImportError:
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Ask Snowflake (Cortex)",
                "The Ask Snowflake dialog is not available in this build.",
            )
            return
        context = self._context_for_dialogs()
        if not context.get("connection_name"):
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Ask Snowflake (Cortex)",
                "Create a Snowflake connection first (Layer > Data Source Manager > Snowflake).",
            )
            return
        dialog = SFAskDialog(
            context_information=context,
            parent=self.iface.mainWindow() if self.iface else None,
        )
        dialog.exec()

    def on_map_brief(self):
        try:
            from .dialogs.sf_map_brief_dialog import SFMapBriefDialog
        except ImportError:
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Map brief (Cortex)",
                "The Map brief dialog is not available in this build.",
            )
            return
        context = self._context_for_dialogs()
        if not context.get("connection_name"):
            QMessageBox.information(
                self.iface.mainWindow() if self.iface else None,
                "Map brief (Cortex)",
                "Create a Snowflake connection first (Layer > Data Source Manager > Snowflake).",
            )
            return
        dialog = SFMapBriefDialog(
            context_information=context,
            iface=self.iface,
            parent=self.iface.mainWindow() if self.iface else None,
        )
        dialog.exec()

    def unload(self):
        self._set_project_storage(False)
        if self.provider:
            QgsApplication.processingRegistry().removeProvider(self.provider)

        QgsGui.sourceSelectProviderRegistry().removeProvider(
            self.sf_source_select_provider
        )
        QgsApplication.dataItemProviderRegistry().removeProvider(
            self.sf_data_item_provider
        )

        if self.locator_filter and self.iface:
            self.iface.deregisterLocatorFilter(self.locator_filter)

        if self.iface is not None:
            try:
                QgsProject.instance().layersAdded.disconnect(self._on_layers_added)
            except (TypeError, RuntimeError):  # not connected
                pass
            if self._load_tracker is not None:
                self._load_tracker.disconnect()
                self._load_tracker = None
            if self.agent_dock is not None:
                self.agent_dock.cancel_tasks()
                self.iface.removeDockWidget(self.agent_dock)
                self.agent_dock.deleteLater()
                self.agent_dock = None
            for action in self.actions:
                self.iface.removePluginMenu("Snowflake", action)
                if self.toolbar is not None:
                    self.toolbar.removeAction(action)
            self.actions = []
            self.mine_map_actions = []
            if self.menu is not None:
                self.iface.pluginMenu().removeAction(self.menu.menuAction())
                self.menu = None
            if self.toolbar is not None:
                self.toolbar.deleteLater()
                self.toolbar = None

        unregister_sf_functions()
