"""Background tasks for the Snowflake Agent dock.

* ``SFListAgentsTask`` - ``SHOW AGENTS IN ACCOUNT`` (limited to what the
  connection's role can see).
* ``SFAgentRunTask`` - non-streaming ``SNOWFLAKE.CORTEX.DATA_AGENT_RUN``.
* ``SFProbeColumnsTask`` - column names/types of a result via ``LIMIT 0`` so
  geometry and X/Y detection use Snowflake's own description, never the rows
  the model returned.
"""

from __future__ import annotations

import threading
import typing

from qgis.core import QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from ..helpers.mappings import SNOWFLAKE_METADATA_TYPE_CODE_DICT
from ..local_grid.agent.response_parser import (
    build_request_body,
    parse_agent_response,
    parse_show_agents,
)
from ..managers.sf_connection_manager import SFConnectionManager, build_op_tag


def _close(cursor) -> None:
    if cursor is None:
        return
    try:
        cursor.close()
    except Exception:  # nosec B110 - best-effort cursor close in finally
        pass


class _SFAgentTaskBase(QgsTask):
    on_handle_error = pyqtSignal(str, str)

    def __init__(self, description: str, connection_name: str) -> None:
        super().__init__(description, QgsTask.Flag.CanCancel)
        self.connection_name = connection_name
        self._run_thread_id: typing.Optional[int] = None
        self._error = ""

    def cancel(self) -> None:
        if self._run_thread_id is not None:
            SFConnectionManager.get_instance().cancel_pending_on_thread(
                self._run_thread_id
            )
        super().cancel()

    def _fail(self, exc: Exception) -> bool:
        self._error = str(exc)
        return False

    def _emit_error_if_failed(self, title: str) -> bool:
        if self._error and not self.isCanceled():
            self.on_handle_error.emit(title, self._error)
        return bool(self._error)


class SFListAgentsTask(_SFAgentTaskBase):
    on_agents = pyqtSignal(object)

    def __init__(self, connection_name: str) -> None:
        super().__init__("Snowflake list Cortex agents", connection_name)
        self._agents: list = []

    def run(self) -> bool:
        cursor = None
        try:
            self._run_thread_id = threading.get_ident()
            cursor = SFConnectionManager.get_instance().execute_query(
                connection_name=self.connection_name,
                query="SHOW AGENTS IN ACCOUNT",
                context_information={"connection_name": self.connection_name},
                op_tag=build_op_tag(
                    "agent_list",
                    connection_name=self.connection_name,
                    kind="cortex",
                ),
            )
            names = [d[0] for d in cursor.description]
            self._agents = parse_show_agents(names, cursor.fetchall())
            return True
        except Exception as e:
            return self._fail(e)
        finally:
            _close(cursor)

    def finished(self, result: bool) -> None:
        if result:
            self.on_agents.emit(self._agents)
        else:
            self._emit_error_if_failed("Could not list Snowflake agents")


class SFAgentRunTask(_SFAgentTaskBase):
    on_response = pyqtSignal(object)

    def __init__(
        self,
        connection_name: str,
        agent_name: str,
        question: str,
        thread_id: typing.Optional[int] = None,
        parent_message_id: typing.Optional[int] = None,
    ) -> None:
        super().__init__("Snowflake Cortex agent run", connection_name)
        self.agent_name = agent_name
        self.body = build_request_body(question, thread_id, parent_message_id)
        self._response = None

    def run(self) -> bool:
        cursor = None
        try:
            self._run_thread_id = threading.get_ident()
            cursor = SFConnectionManager.get_instance().execute_query_with_params(
                connection_name=self.connection_name,
                query=(
                    "SELECT SNOWFLAKE.CORTEX.DATA_AGENT_RUN("
                    "%(agent)s, %(body)s, TRUE)"
                ),
                params={"agent": self.agent_name, "body": self.body},
                context_information={"connection_name": self.connection_name},
                op_tag=build_op_tag(
                    "agent_run",
                    connection_name=self.connection_name,
                    kind="cortex",
                ),
            )
            row = cursor.fetchone()
            if not row or row[0] is None:
                self._error = "The agent returned no response."
                return False
            self._response = parse_agent_response(row[0])
            return True
        except Exception as e:
            return self._fail(e)
        finally:
            _close(cursor)

    def finished(self, result: bool) -> None:
        if result:
            self.on_response.emit(self._response)
        else:
            self._emit_error_if_failed("Agent run failed")


class SFProbeColumnsTask(_SFAgentTaskBase):
    """Describe the columns of ``sql`` without fetching rows."""

    on_columns = pyqtSignal(object)

    def __init__(self, connection_name: str, sql: str) -> None:
        super().__init__("Snowflake describe agent result", connection_name)
        self.sql = sql
        self._columns: typing.List[typing.Dict[str, str]] = []

    def run(self) -> bool:
        cursor = None
        try:
            self._run_thread_id = threading.get_ident()
            cursor = SFConnectionManager.get_instance().execute_query(
                connection_name=self.connection_name,
                query=f"SELECT * FROM ({self.sql}) LIMIT 0",  # nosec B608 - sql is validated read-only by the dock before this task is created
                context_information={"connection_name": self.connection_name},
                op_tag=build_op_tag(
                    "agent_probe",
                    connection_name=self.connection_name,
                    kind="sql",
                ),
            )
            for desc in cursor.description:
                meta = SNOWFLAKE_METADATA_TYPE_CODE_DICT.get(desc[1], {})
                self._columns.append(
                    {"name": desc[0], "type": str(meta.get("name", ""))}
                )
            return True
        except Exception as e:
            return self._fail(e)
        finally:
            _close(cursor)

    def finished(self, result: bool) -> None:
        if result:
            self.on_columns.emit(self._columns)
        else:
            self._emit_error_if_failed("Could not describe the agent result")
