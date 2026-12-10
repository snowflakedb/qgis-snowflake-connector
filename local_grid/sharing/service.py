"""Glue between the pure sharing stores and the plugin's Snowflake connections."""

from __future__ import annotations

from typing import List, Optional

from ...helpers.utils import (
    decodeUri,
    get_auth_information,
    get_connection_child_groups,
    get_qsettings,
    resolve_authcfg_connection_name,
)
from ...managers.sf_connection_manager import SFConnectionManager, build_op_tag
from . import project_store, style_store
from .location import parse_location
from .project_store import ProjectStore, SnowflakeStage
from .style_store import StyleStore

PROVIDER_KEY = "snowflakedb"


def _group(connection_name: str) -> str:
    return f"connections/{connection_name}/sharing"


def get_location(connection_name: str) -> str:
    settings = get_qsettings()
    settings.beginGroup(_group(connection_name))
    try:
        return str(settings.value("location", "", type=str) or "")
    finally:
        settings.endGroup()


def auto_default_enabled(connection_name: str) -> bool:
    settings = get_qsettings()
    settings.beginGroup(_group(connection_name))
    try:
        return str(settings.value("auto_default_style", False)).lower() in ("true", "1")
    finally:
        settings.endGroup()


def save_settings(connection_name: str, location: str, auto_default: bool) -> None:
    parse_location(location)
    settings = get_qsettings()
    settings.beginGroup(_group(connection_name))
    try:
        settings.setValue("location", location)
        settings.setValue("auto_default_style", bool(auto_default))
    finally:
        settings.endGroup()
    settings.sync()


def connection_names() -> List[str]:
    return sorted(get_connection_child_groups())


def default_location(connection_name: str) -> str:
    """Suggest ``<connection database>.PUBLIC`` when nothing is configured yet."""
    saved = get_location(connection_name)
    if saved:
        return saved
    database = str(get_auth_information(connection_name).get("database") or "")
    return f"{database}.PUBLIC" if database else ""


def make_execute(connection_name: str, op: str):
    """Return ``execute(sql) -> rows`` running on the connection with a QUERY_TAG."""
    manager = SFConnectionManager.get_instance()

    def execute(sql: str) -> list:
        cursor = manager.execute_query(
            connection_name=connection_name,
            query=sql,
            context_information={"connection_name": connection_name},
            op_tag=build_op_tag(op, connection_name=connection_name),
        )
        try:
            return cursor.fetchall() if cursor.description else []
        finally:
            cursor.close()

    return execute


def run_setup(connection_name: str, location: str, statements: List[str]) -> None:
    execute = make_execute(connection_name, "stage_sharing_setup")
    for statement in statements:
        execute(statement)


def setup_statements(location: str) -> List[str]:
    """Every DDL statement the sharing setup runs (schema is created once)."""
    statements = style_store.setup_statements(location)
    for statement in project_store.setup_statements(location)[1:]:
        statements.append(statement)
    return statements


# --- Styles -----------------------------------------------------------------


def style_store_for_uri(uri: str) -> Optional[StyleStore]:
    """Store for the table behind a ``snowflakedb`` layer URI, or ``None``.

    ``None`` when the layer is a SQL-query layer, the connection is unknown, or
    no sharing location has been set up for the connection.
    """
    parts = decodeUri(uri)
    connection_name = parts.get("connection_name", "")
    table = parts.get("table_name", "")
    geom = parts.get("geom_column", "")
    if not connection_name or not table or not geom or parts.get("sql_query"):
        return None
    location = get_location(connection_name)
    if not location:
        return None
    database = str(get_auth_information(connection_name).get("database") or "")
    return StyleStore(
        make_execute(connection_name, "shared_style"),
        location,
        database,
        parts.get("schema_name", ""),
        table,
        geom,
    )


def layer_style_store(layer) -> Optional[StyleStore]:
    if layer.providerType() != PROVIDER_KEY:
        return None
    return style_store_for_uri(layer.source())


# --- Projects ---------------------------------------------------------------


def project_store_for(uri: "project_store.ProjectUri") -> ProjectStore:
    execute = make_execute(uri.connection, "shared_project")
    return ProjectStore(execute, SnowflakeStage(execute, uri.location), uri.location)


def sanitize_for_upload(data: bytes) -> bytes:
    return project_store.sanitize_project_bytes(data, resolve_authcfg_connection_name)
