"""Snowflake Agent dock: ask a Cortex Agent, verify its SQL, add results to the map.

Verification-first: every result is shown as a card (SQL, ``query_id``, row
count, truncation warning). Layers are built only by re-running a read-only,
row-capped SQL statement in Snowflake - never from rows the model returned.
"""

from __future__ import annotations

import typing

from qgis.core import Qgis, QgsApplication, QgsMessageLog
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDockWidget,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...helpers.sql import sql_statement_is_read_only
from ...helpers.utils import get_connection_child_groups
from ...tasks.sf_agent_run_task import (
    SFAgentRunTask,
    SFListAgentsTask,
    SFProbeColumnsTask,
)
from ...tasks.sf_convert_sql_query_to_layer_task import (
    SFConvertSQLQueryToLayerTask,
)
from ..crs_resolver import get_mine_grids
from .layer_sql import (
    KIND_LONLAT,
    KIND_XY,
    LONLAT_WARNING,
    LayerSqlError,
    detect_coordinate_columns,
    geometry_column,
    prepare_layer_sql,
)
from .response_parser import (
    MAX_PREVIEW_SQL_CHARS,
    AgentResponse,
    QueryCard,
    describe_card,
    truncation_warning,
)
from .session import (
    conversation_group_name,
    layer_ids_to_replace,
    record_added,
    should_skip_duplicate,
)
from .style_apply import apply_style_spec
from .style_spec import style_from_map_spec

_TITLE = "Snowflake Agent"


def _log(message: str, level=Qgis.MessageLevel.Info) -> None:
    QgsMessageLog.logMessage(message, "Snowflake Plugin", level)


def default_srid(connection_name: str) -> int:
    """SRID used for X/Y points: the mapped mine grid (0 preferred)."""
    grids = get_mine_grids(connection_name)
    if not grids or 0 in grids:
        return 0
    return min(grids)


class SFAgentDock(QDockWidget):
    def __init__(self, parent: typing.Optional[QWidget] = None) -> None:
        super().__init__(_TITLE, parent)
        self.setObjectName("SnowflakeAgentDock")
        self._tasks: list = []
        self._agents: list = []
        self._thread_id: typing.Optional[int] = None
        self._parent_message_id: typing.Optional[int] = None
        self._group_name = ""
        self._last_question = ""
        self._last_response: typing.Optional[AgentResponse] = None
        self._add_queue: typing.List[QueryCard] = []
        self._add_index = 0
        self._added_query_ids: typing.Set[str] = set()
        self._layers_by_query_id: typing.Dict[str, list] = {}
        self._pending_replace_ids: typing.List[str] = []
        self._pending_query_id = ""
        self._build_ui()
        self._populate_connections()

    # --- UI -------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        layout = QVBoxLayout(root)

        notice = QLabel(
            "Experimental. Your question is sent to the selected Snowflake "
            "Cortex Agent. Always check the SQL before adding results to the map."
        )
        notice.setWordWrap(True)
        notice.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(notice)

        row = QHBoxLayout()
        self.connection_combo = QComboBox()
        self.connection_combo.currentTextChanged.connect(self._on_connection_changed)
        row.addWidget(self.connection_combo, stretch=1)
        self.agent_combo = QComboBox()
        self.agent_combo.currentIndexChanged.connect(self._reset_thread)
        row.addWidget(self.agent_combo, stretch=2)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self._refresh_agents)
        row.addWidget(self.refresh_btn)
        layout.addLayout(row)

        self.status_label = QLabel("")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.results_layout = QVBoxLayout()
        self.results_layout.addStretch(1)
        results_host = QWidget()
        results_host.setLayout(self.results_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(results_host)
        layout.addWidget(scroll, stretch=1)

        self.question_edit = QPlainTextEdit()
        self.question_edit.setPlaceholderText(
            "Ask a question, e.g. Which haul trucks were idle in pit 3 yesterday?"
        )
        self.question_edit.setMaximumHeight(80)
        layout.addWidget(self.question_edit)

        buttons = QHBoxLayout()
        self.ask_btn = QPushButton("Ask")
        self.ask_btn.clicked.connect(self._on_ask)
        buttons.addWidget(self.ask_btn)
        self.add_all_btn = QPushButton("Add all to map")
        self.add_all_btn.setEnabled(False)
        self.add_all_btn.clicked.connect(self._on_add_all)
        buttons.addWidget(self.add_all_btn)
        self.new_btn = QPushButton("New conversation")
        self.new_btn.clicked.connect(self._on_new_conversation)
        buttons.addWidget(self.new_btn)
        layout.addLayout(buttons)

        self.setWidget(root)

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.ask_btn.setEnabled(not busy)
        self.refresh_btn.setEnabled(not busy)
        self.status_label.setText(message)

    def _error(self, title: str, message: str) -> None:
        self._set_busy(False)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        box.exec()

    def _add_task(self, task) -> None:
        self._tasks.append(task)
        task.on_handle_error.connect(self._error)
        QgsApplication.taskManager().addTask(task)

    # --- connections and agents ----------------------------------------

    def _populate_connections(self) -> None:
        self.connection_combo.clear()
        self.connection_combo.addItems(get_connection_child_groups())

    def _on_connection_changed(self, _name: str) -> None:
        self._reset_thread()
        self._refresh_agents()

    def _refresh_agents(self) -> None:
        connection = self.connection_combo.currentText()
        self.agent_combo.clear()
        self._agents = []
        if not connection:
            return
        self._set_busy(True, "Listing agents...")
        task = SFListAgentsTask(connection)
        task.on_agents.connect(self._on_agents)
        self._add_task(task)

    def _on_agents(self, agents) -> None:
        self._set_busy(False, "" if agents else "No agents visible to this role.")
        self._agents = list(agents)
        self.agent_combo.clear()
        for agent in self._agents:
            self.agent_combo.addItem(agent.label, agent)

    # --- conversation ---------------------------------------------------

    def _reset_thread(self, *_args) -> None:
        self._thread_id = None
        self._parent_message_id = None
        self._group_name = ""
        self._added_query_ids.clear()
        self._layers_by_query_id.clear()

    def _on_new_conversation(self) -> None:
        self._reset_thread()
        while self.results_layout.count() > 1:
            item = self.results_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.add_all_btn.setEnabled(False)
        self._last_response = None

    def _on_ask(self) -> None:
        question = self.question_edit.toPlainText().strip()
        connection = self.connection_combo.currentText()
        agent = self.agent_combo.currentData()
        if not question or not connection or agent is None:
            QMessageBox.information(
                self, _TITLE, "Choose a connection and agent, then enter a question."
            )
            return
        self._last_question = question
        if not self._group_name:
            self._group_name = conversation_group_name(question)
        self._add_text_block("You", question)
        self._set_busy(True, "Waiting for the agent...")
        task = SFAgentRunTask(
            connection,
            agent.qualified_name,
            question,
            self._thread_id,
            self._parent_message_id,
        )
        task.on_response.connect(self._on_response)
        self._add_task(task)
        self.question_edit.clear()

    def _on_response(self, response: AgentResponse) -> None:
        self._set_busy(False)
        if response.error:
            self._add_text_block("Agent", response.error)
            return
        self._last_response = response
        if response.thread_id is not None:
            self._thread_id = response.thread_id
            self._parent_message_id = response.assistant_message_id or 0
        if response.text:
            self._add_text_block("Agent", response.text)
        for warning in response.warnings:
            self._add_text_block("Warning", warning)
        for card in response.cards:
            self._add_card(card)
        for _map in response.maps:
            self._add_text_block(
                "Map",
                "The agent returned a map; its styling will be applied to "
                "layers you add (single, categorized, graduated or diverging).",
            )
        self.add_all_btn.setEnabled(any(c.can_add_to_map for c in response.cards))

    def _insert(self, widget: QWidget) -> None:
        self.results_layout.insertWidget(self.results_layout.count() - 1, widget)

    def _add_text_block(self, who: str, text: str) -> None:
        label = QLabel(f"{who}: {text}")
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setFrameShape(QFrame.Shape.StyledPanel)
        self._insert(label)

    def _add_card(self, card: QueryCard) -> None:
        box = QGroupBox(card.title or card.tool_name or "Query result")
        layout = QVBoxLayout(box)
        summary = QLabel(describe_card(card))
        summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(summary)
        warning = truncation_warning(card)
        if warning:
            warn_label = QLabel(warning)
            warn_label.setWordWrap(True)
            warn_label.setTextFormat(Qt.TextFormat.PlainText)
            warn_label.setStyleSheet("color: #b45309;")
            layout.addWidget(warn_label)
        sql_view = QPlainTextEdit(card.sql[:MAX_PREVIEW_SQL_CHARS] or "(no SQL returned)")
        sql_view.setReadOnly(True)
        sql_view.setMaximumHeight(110)
        layout.addWidget(sql_view)
        row = QHBoxLayout()
        can_add = card.can_add_to_map and sql_statement_is_read_only(card.sql)
        add_btn = QPushButton("Add to map")
        add_btn.setEnabled(can_add)
        if card.can_add_to_map and not can_add:
            add_btn.setToolTip("Only read-only SELECT statements can be added.")
        add_btn.clicked.connect(lambda _=False, c=card: self._start_add([c], replace=False))
        row.addWidget(add_btn)
        replace_btn = QPushButton("Replace on map")
        already = should_skip_duplicate(card.query_id, self._added_query_ids)
        replace_btn.setEnabled(can_add and already)
        replace_btn.setToolTip(
            "Replace the layer previously added from this query id."
            if already
            else "Available after this query has been added once."
        )
        replace_btn.clicked.connect(
            lambda _=False, c=card: self._start_add([c], replace=True)
        )
        row.addWidget(replace_btn)
        layout.addLayout(row)
        self._insert(box)

    # --- add to map -----------------------------------------------------

    def _on_add_all(self) -> None:
        if self._last_response is not None:
            cards = [
                c
                for c in self._last_response.cards
                if c.can_add_to_map
                and sql_statement_is_read_only(c.sql)
                and not should_skip_duplicate(c.query_id, self._added_query_ids)
            ]
            self._start_add(cards, replace=False)

    def _start_add(self, cards: typing.List[QueryCard], replace: bool = False) -> None:
        self._add_queue = list(cards)
        self._add_index = 0
        self._replace_mode = replace
        self._next_card()

    def _next_card(self, *_args) -> None:
        if not self._add_queue:
            self._set_busy(False)
            return
        card = self._add_queue.pop(0)
        self._add_index += 1
        self._set_busy(True, "Checking result columns...")
        task = SFProbeColumnsTask(self.connection_combo.currentText(), card.sql)
        task.on_columns.connect(lambda cols, c=card: self._on_columns(c, cols))
        task.taskTerminated.connect(self._next_card)
        self._add_task(task)

    def _choose_coordinates(self, options):
        """Ask which coordinate pair to use; returns a pair or ``None``."""
        if len(options) == 1 and options[0].kind == KIND_XY:
            return options[0]
        box = QMessageBox(self)
        box.setWindowTitle(_TITLE)
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("The result has no geometry column. Create points from coordinates?")
        buttons = {}
        for opt in options:
            if opt.kind == KIND_XY:
                label = f"X/Y as mine grid point ({opt.x}, {opt.y})"
            else:
                label = f"Lat/lon as WGS84 ({opt.x}, {opt.y})"
            buttons[box.addButton(label, QMessageBox.ButtonRole.AcceptRole)] = opt
        box.addButton(QMessageBox.StandardButton.Cancel)
        if any(o.kind == KIND_LONLAT for o in options):
            box.setInformativeText(LONLAT_WARNING)
        box.exec()
        return buttons.get(box.clickedButton())

    def _on_columns(self, card: QueryCard, columns) -> None:
        connection = self.connection_combo.currentText()
        coordinates = None
        if geometry_column(columns) is None:
            options = detect_coordinate_columns(columns)
            if not options:
                self._error(
                    _TITLE,
                    "This result has no geometry column and no X/Y or lon/lat "
                    "columns, so it cannot be mapped.",
                )
                self._next_card()
                return
            coordinates = self._choose_coordinates(options)
            if coordinates is None:
                self._next_card()
                return
        try:
            layer_sql = prepare_layer_sql(
                card.sql, columns, coordinates, srid=default_srid(connection)
            )
        except LayerSqlError as e:
            self._error(_TITLE, str(e))
            self._next_card()
            return

        if (
            not getattr(self, "_replace_mode", False)
            and should_skip_duplicate(card.query_id, self._added_query_ids)
        ):
            self._add_text_block(
                "Map",
                f"Skipped duplicate query_id {card.query_id}; "
                "use Replace on map to refresh it.",
            )
            self._next_card()
            return

        self._pending_query_id = card.query_id or ""
        self._pending_replace_ids = (
            layer_ids_to_replace(card.query_id, self._layers_by_query_id)
            if getattr(self, "_replace_mode", False)
            else []
        )
        name = card.title or f"{self._last_question[:40]} #{self._add_index}"
        task = SFConvertSQLQueryToLayerTask(
            query=layer_sql.sql,
            layer_name=name,
            context_information={
                "connection_name": connection,
                "geo_column_name": layer_sql.geom_column,
                "geo_column_type_is_h3": False,
                "h3_sf_col_type": None,
            },
            group_name=self._group_name,
        )
        task.on_layers_added.connect(self._style_layers)
        task.taskCompleted.connect(self._next_card)
        task.taskTerminated.connect(self._next_card)
        self._tasks.append(task)
        task.on_handle_error.connect(self._error)
        self._set_busy(True, f"Adding '{name}'...")
        QgsApplication.taskManager().addTask(task)

    def _style_layers(self, layers) -> None:
        """Record layers, optionally replace earlier ones, then apply style."""
        from qgis.core import QgsProject

        if self._pending_replace_ids:
            project = QgsProject.instance()
            for lid in self._pending_replace_ids:
                layer = project.mapLayer(lid)
                if layer is not None:
                    project.removeMapLayer(lid)
            self._pending_replace_ids = []
        record_added(
            self._pending_query_id,
            [layer.id() for layer in layers],
            self._added_query_ids,
            self._layers_by_query_id,
        )
        self._pending_query_id = ""
        if self._last_response is None or not self._last_response.maps:
            return
        for layer in layers:
            names = [f.name() for f in layer.fields()]
            style = style_from_map_spec(self._last_response.maps[0].map_spec, names)
            try:
                apply_style_spec(layer, style)
            except Exception as e:  # styling must never break layer loading
                _log(f"Agent style not applied: {e}", Qgis.MessageLevel.Warning)

    # --- teardown -------------------------------------------------------

    def cancel_tasks(self) -> None:
        """Cancel in-flight work (called when the plugin unloads)."""
        for task in self._tasks:
            try:
                task.cancel()
            except Exception:  # nosec B110 - task may already be finished; best-effort cancel
                pass
