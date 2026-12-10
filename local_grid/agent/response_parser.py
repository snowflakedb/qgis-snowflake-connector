"""Parse Cortex Agent ``DATA_AGENT_RUN`` responses (no QGIS imports).

The non-streaming response is one JSON object::

    {"role": "assistant",
     "content": [{"type": "text" | "thinking" | "tool_use" | "tool_result"
                  | "table" | "chart" | "map", ...}],
     "warnings": [{"code": ..., "message": ...}],
     "metadata": {"thread_id": ..., "assistant_message_id": ..., ...}}

SQL results in a response can be partial, and the model's text is not a
reliable source of rows. This parser therefore only extracts *references*
(SQL text, ``query_id``, row counts, a truncation flag); layers are always
built by re-running the SQL in Snowflake, never from the returned rows.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

try:
    from ...helpers.sql import quote_identifier
except ImportError:  # pragma: no cover - tests import ``local_grid`` top-level
    from helpers.sql import quote_identifier

MAX_PREVIEW_SQL_CHARS = 4000


@dataclass
class QueryCard:
    """One SQL result produced by the agent (a tool result or table item)."""

    sql: str = ""
    query_id: str = ""
    title: str = ""
    tool_name: str = ""
    columns: List[Dict[str, str]] = field(default_factory=list)
    row_count: int = 0
    rows_returned: int = 0
    truncated: bool = False

    @property
    def can_add_to_map(self) -> bool:
        return bool(self.sql.strip())


@dataclass
class MapItem:
    tool_use_id: str = ""
    map_spec: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResponse:
    text: str = ""
    cards: List[QueryCard] = field(default_factory=list)
    maps: List[MapItem] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    thread_id: Optional[int] = None
    assistant_message_id: Optional[int] = None
    error: str = ""


@dataclass
class AgentInfo:
    name: str
    database: str
    schema: str
    comment: str = ""

    @property
    def qualified_name(self) -> str:
        return ".".join(
            quote_identifier(part)
            for part in (self.database, self.schema, self.name)
        )

    @property
    def label(self) -> str:
        return f"{self.database}.{self.schema}.{self.name}"


def parse_show_agents(
    column_names: List[str], rows: List[Any]
) -> List[AgentInfo]:
    """Turn ``SHOW AGENTS`` output into :class:`AgentInfo` entries."""
    index = {str(n).lower(): i for i, n in enumerate(column_names)}
    if not {"name", "database_name", "schema_name"} <= set(index):
        return []
    comment_idx = index.get("comment")
    agents = []
    for row in rows:
        name = row[index["name"]]
        if not name:
            continue
        comment = row[comment_idx] if comment_idx is not None else ""
        agents.append(
            AgentInfo(
                name=str(name),
                database=str(row[index["database_name"]] or ""),
                schema=str(row[index["schema_name"]] or ""),
                comment=str(comment or ""),
            )
        )
    return agents


def build_request_body(
    question: str,
    thread_id: Optional[int] = None,
    parent_message_id: Optional[int] = None,
) -> str:
    """JSON request body for a non-streaming run (one user message)."""
    body: Dict[str, Any] = {
        "messages": [
            {
                "role": "user",
                "content": [{"type": "text", "text": question}],
            }
        ],
        "stream": False,
    }
    if thread_id is not None:
        body["thread_id"] = int(thread_id)
        body["parent_message_id"] = int(parent_message_id or 0)
    return json.dumps(body)


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _result_set_columns(result_set: Dict[str, Any]) -> List[Dict[str, str]]:
    meta = result_set.get("resultSetMetaData") or {}
    columns = []
    for entry in meta.get("rowType") or []:
        if isinstance(entry, dict) and entry.get("name"):
            columns.append(
                {"name": str(entry["name"]), "type": str(entry.get("type") or "")}
            )
    return columns


def _result_set_counts(result_set: Dict[str, Any]):
    """Return ``(row_count, rows_returned, truncated_by_counts)``."""
    meta = result_set.get("resultSetMetaData") or {}
    data = result_set.get("data")
    returned = len(data) if isinstance(data, list) else 0
    reported = _as_int(meta.get("numRows"))
    total = max(reported, returned) if reported is not None else returned
    partitions = meta.get("partitionInfo")
    truncated = bool(
        (reported is not None and reported > returned)
        or (isinstance(partitions, list) and len(partitions) > 1)
    )
    return total, returned, truncated


def _fill_card(card: QueryCard, block: Dict[str, Any]) -> None:
    """Merge a ``json`` tool-result block / table body into ``card``."""
    if block.get("sql") and not card.sql:
        card.sql = str(block["sql"])
    if block.get("query_id") and not card.query_id:
        card.query_id = str(block["query_id"])
    if block.get("title") and not card.title:
        card.title = str(block["title"])
    result_set = block.get("result_set")
    if isinstance(result_set, dict):
        if not card.query_id and result_set.get("statementHandle"):
            card.query_id = str(result_set["statementHandle"])
        columns = _result_set_columns(result_set)
        if columns and not card.columns:
            card.columns = columns
        total, returned, by_counts = _result_set_counts(result_set)
        card.row_count = max(card.row_count, total)
        card.rows_returned = max(card.rows_returned, returned)
        card.truncated = card.truncated or by_counts
    if block.get("result_set_truncated"):
        card.truncated = True


def _find_card(cards: List[QueryCard], query_id: str, sql: str):
    for card in cards:
        if query_id and card.query_id == query_id:
            return card
        if not query_id and sql and card.sql == sql:
            return card
    return None


def _parse_map_spec(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def parse_agent_response(raw: Any) -> AgentResponse:
    """Parse the JSON string (or already-decoded object) from a run."""
    response = AgentResponse()
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            response.error = "The agent returned a response that is not valid JSON."
            return response
    if not isinstance(raw, dict):
        response.error = "The agent returned an unexpected response."
        return response

    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    response.thread_id = _as_int(metadata.get("thread_id", raw.get("thread_id")))
    response.assistant_message_id = _as_int(
        metadata.get("assistant_message_id", raw.get("assistant_message_id"))
    )
    for warning in raw.get("warnings") or []:
        if isinstance(warning, dict):
            message = warning.get("message") or warning.get("code")
        else:
            message = warning
        if message:
            response.warnings.append(str(message))

    content = raw.get("content")
    if not isinstance(content, list):
        err = raw.get("error") if isinstance(raw.get("error"), dict) else raw
        response.error = str(
            err.get("message") or "The agent response has no content."
        )
        return response

    texts: List[str] = []
    tool_sql: Dict[str, str] = {}
    for item in content:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            text = str(item.get("text") or "").strip()
            if text:
                texts.append(text)
        elif kind == "tool_use":
            use = item.get("tool_use") or {}
            sql = (use.get("input") or {}).get("sql")
            if use.get("tool_use_id") and sql:
                tool_sql[str(use["tool_use_id"])] = str(sql)
        elif kind == "tool_result":
            _handle_tool_result(response, item.get("tool_result") or {}, tool_sql)
        elif kind == "table":
            table = item.get("table") or {}
            query_id = str(table.get("query_id") or "")
            card = _find_card(response.cards, query_id, "")
            if card is None:
                card = QueryCard(
                    sql=tool_sql.get(str(table.get("tool_use_id") or ""), "")
                )
                response.cards.append(card)
            _fill_card(card, table)
        elif kind == "map":
            body = item.get("map") or {}
            spec = _parse_map_spec(body.get("map_spec"))
            if spec:
                response.maps.append(
                    MapItem(str(body.get("tool_use_id") or ""), spec)
                )
            else:
                response.warnings.append(
                    "The agent returned a map that could not be read."
                )
    response.text = "\n\n".join(texts)
    return response


def _handle_tool_result(
    response: AgentResponse, result: Dict[str, Any], tool_sql: Dict[str, str]
) -> None:
    status = str(result.get("status") or "").lower()
    name = str(result.get("name") or "")
    use_id = str(result.get("tool_use_id") or "")
    if status and status != "success":
        response.warnings.append(f"Tool '{name or use_id}' finished with status {status}.")
    for entry in result.get("content") or []:
        block = entry.get("json") if isinstance(entry, dict) else None
        if not isinstance(block, dict):
            continue
        if not (block.get("sql") or block.get("query_id") or block.get("result_set")):
            continue
        query_id = str(block.get("query_id") or "")
        sql = str(block.get("sql") or tool_sql.get(use_id, ""))
        card = _find_card(response.cards, query_id, sql)
        if card is None:
            card = QueryCard(tool_name=name)
            response.cards.append(card)
        if not card.sql and use_id in tool_sql:
            card.sql = tool_sql[use_id]
        _fill_card(card, block)


def describe_card(card: QueryCard) -> str:
    """One-line summary: rows, truncation, query id."""
    if card.truncated:
        shown = card.rows_returned
        rows = (
            f"{card.row_count} rows reported, {shown} returned (truncated)"
            if card.row_count > shown
            else f"{shown} rows returned (truncated)"
        )
    else:
        rows = f"{card.row_count} row(s)"
    parts = [rows]
    if card.query_id:
        parts.append(f"query_id {card.query_id}")
    return " | ".join(parts)


def truncation_warning(card: QueryCard) -> str:
    """User-visible warning, or empty string when the result is complete."""
    if not card.truncated:
        return ""
    return (
        "The agent's result was truncated. Add to map re-runs the SQL in "
        "Snowflake instead of using these rows."
    )
