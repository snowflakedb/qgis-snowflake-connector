"""Catalog lookups used by the window dialog (runs on the caller's thread)."""

from __future__ import annotations

from typing import Dict, List, Tuple

from ...helpers.sql import quote_literal
from ...managers.sf_connection_manager import SFConnectionManager, build_op_tag


def list_table_columns(context_information: Dict[str, str]) -> List[Tuple[str, str]]:
    """``(column_name, data_type)`` for a table, excluding spatial columns."""
    connection_name = context_information["connection_name"]
    query = (
        "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "  # nosec B608 - values escaped via quote_literal
        f"WHERE TABLE_CATALOG = {quote_literal(context_information['database_name'])} "
        f"AND TABLE_SCHEMA = {quote_literal(context_information['schema_name'])} "
        f"AND TABLE_NAME = {quote_literal(context_information['table_name'])} "
        "AND DATA_TYPE NOT IN ('GEOMETRY', 'GEOGRAPHY') "
        "ORDER BY ORDINAL_POSITION"
    )
    cursor = SFConnectionManager.get_instance().execute_query(
        connection_name=connection_name,
        query=query,
        context_information=context_information,
        op_tag=build_op_tag(
            "window_columns",
            connection_name=connection_name,
            schema=context_information["schema_name"],
            table=context_information["table_name"],
        ),
    )
    try:
        return [(row[0], row[1]) for row in cursor.fetchall()]
    finally:
        cursor.close()
