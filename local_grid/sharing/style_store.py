"""Shared layer styles stored in a Snowflake table (no QGIS imports).

A style is identified by the table it belongs to (source database, schema,
table, geometry column) plus a style name. Only QML is ever loaded back, and
only after ``validate_qml``: the payload must be a plain QGIS layer style with
no actions, form init code, embedded QML/HTML widgets, map tips or virtual
fields (expression fields).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

try:
    from ...helpers.sql import quote_literal
except ImportError:  # pragma: no cover - plain-Python test import path
    from helpers.sql import quote_literal

from .location import STYLES_TABLE, qualify

MAX_QML_BYTES = 500_000
MAX_SLD_BYTES = 500_000
MAX_NAME_CHARS = 128
MAX_DESCRIPTION_CHARS = 1_000

# Elements that can carry executable or scripted content in a layer style.
_FORBIDDEN_TAGS = frozenset(
    {
        "actionsetting",  # layer actions (shell / Python / URL)
        "attributeeditorqmlelement",  # embedded QML widget code
        "attributeeditorhtmlelement",  # embedded HTML widget with expressions
        "pythoncode",
        "macro",
    }
)
# Elements that are only dangerous when they hold something.
_CODE_TAGS = frozenset({"editforminit", "editforminitcode", "editforminitfilepath"})

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class StyleRecord:
    style_id: str
    name: str
    qml: str = ""
    description: str = ""
    owner: str = ""
    updated_at: str = ""
    is_default: bool = False


def validate_style_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise ValueError("Enter a style name.")
    if len(name) > MAX_NAME_CHARS or _CONTROL.search(name):
        raise ValueError(
            f"Style names are at most {MAX_NAME_CHARS} characters with no control characters."
        )
    return name


def validate_description(description: str) -> str:
    description = (description or "").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise ValueError(f"Descriptions are at most {MAX_DESCRIPTION_CHARS} characters.")
    return description


def validate_qml(qml: str) -> str:
    """Return ``qml`` when it is a plain QGIS layer style, else raise ``ValueError``."""
    if not qml or not qml.strip():
        raise ValueError("The style is empty.")
    if len(qml.encode("utf-8")) > MAX_QML_BYTES:
        raise ValueError(f"The style is larger than {MAX_QML_BYTES // 1000} KB.")
    if re.search(r"<!ENTITY", qml, re.IGNORECASE):
        raise ValueError("The style declares XML entities, which are not allowed.")
    try:
        root = ET.fromstring(qml)
    except ET.ParseError as e:
        raise ValueError(f"The style is not valid XML: {e}") from None
    if root.tag != "qgis":
        raise ValueError("The payload is not a QGIS layer style (root element is not 'qgis').")
    for element in root.iter():
        tag = element.tag.lower()
        if tag in _FORBIDDEN_TAGS:
            raise ValueError(
                f"Styles with <{element.tag}> content (actions or embedded code) are not allowed."
            )
        if tag in _CODE_TAGS and (element.text or "").strip():
            raise ValueError(f"Styles with form init code (<{element.tag}>) are not allowed.")
        if tag == "editforminitusecode" and (element.text or "").strip().lower() in ("1", "true"):
            raise ValueError("Styles that run form init code are not allowed.")
        # QGIS always writes an empty <mapTip enabled="1"/>; only content is risky.
        if tag == "maptip" and (
            (element.text or "").strip() or any(True for _ in element)
        ):
            raise ValueError("Styles with a map tip are not allowed.")
        if tag == "expressionfields" and any(True for _ in element):
            raise ValueError("Styles with virtual (expression) fields are not allowed.")
    return qml


def validate_sld(sld: Optional[str]) -> str:
    """SLD is stored for other tools only and never loaded back; size-limit it."""
    sld = sld or ""
    if len(sld.encode("utf-8")) > MAX_SLD_BYTES:
        return ""
    if re.search(r"<!ENTITY", sld, re.IGNORECASE):
        return ""
    return sld


# --- SQL --------------------------------------------------------------------


def setup_statements(location: str) -> List[str]:
    """DDL for the style table. Run only after an explicit user confirmation."""
    database, schema = location.split(".")
    return [
        f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}",
        f"CREATE TABLE IF NOT EXISTS {qualify(location, STYLES_TABLE)} (\n"
        "  ID NUMBER AUTOINCREMENT,\n"
        "  SOURCE_DATABASE VARCHAR NOT NULL,\n"
        "  SCHEMA_NAME VARCHAR NOT NULL,\n"
        "  TABLE_NAME VARCHAR NOT NULL,\n"
        "  GEOM_COLUMN VARCHAR NOT NULL,\n"
        "  STYLE_NAME VARCHAR NOT NULL,\n"
        "  QML VARCHAR NOT NULL,\n"
        "  SLD VARCHAR,\n"
        "  DESCRIPTION VARCHAR,\n"
        "  OWNER VARCHAR,\n"
        "  UPDATED_AT TIMESTAMP_NTZ,\n"
        "  IS_DEFAULT BOOLEAN DEFAULT FALSE\n"
        ")",
    ]


def _identity(source_database: str, schema_name: str, table_name: str, geom_column: str) -> str:
    return (
        f"SOURCE_DATABASE = {quote_literal(source_database)} "
        f"AND SCHEMA_NAME = {quote_literal(schema_name)} "
        f"AND TABLE_NAME = {quote_literal(table_name)} "
        f"AND GEOM_COLUMN = {quote_literal(geom_column)}"
    )


_SELECT_COLUMNS = "ID, STYLE_NAME, DESCRIPTION, OWNER, TO_VARCHAR(UPDATED_AT), IS_DEFAULT"


def save_statements(
    location: str,
    identity: Sequence[str],
    name: str,
    qml: str,
    sld: str = "",
    description: str = "",
    use_as_default: bool = False,
) -> List[str]:
    """Statements that upsert one style (and clear other defaults when needed)."""
    name = validate_style_name(name)
    description = validate_description(description)
    qml = validate_qml(qml)
    sld = validate_sld(sld)
    table = qualify(location, STYLES_TABLE)
    where = _identity(*identity)
    statements: List[str] = []
    if use_as_default:
        statements.append(
            f"UPDATE {table} SET IS_DEFAULT = FALSE WHERE {where} "
            f"AND STYLE_NAME <> {quote_literal(name)}"
        )
    database, schema_name, table_name, geom = (quote_literal(v) for v in identity)
    statements.append(
        f"MERGE INTO {table} t USING (SELECT {database} AS SOURCE_DATABASE, "
        f"{schema_name} AS SCHEMA_NAME, {table_name} AS TABLE_NAME, "
        f"{geom} AS GEOM_COLUMN, {quote_literal(name)} AS STYLE_NAME) s "
        "ON t.SOURCE_DATABASE = s.SOURCE_DATABASE AND t.SCHEMA_NAME = s.SCHEMA_NAME "
        "AND t.TABLE_NAME = s.TABLE_NAME AND t.GEOM_COLUMN = s.GEOM_COLUMN "
        "AND t.STYLE_NAME = s.STYLE_NAME "
        f"WHEN MATCHED THEN UPDATE SET QML = {quote_literal(qml)}, "
        f"SLD = {quote_literal(sld)}, DESCRIPTION = {quote_literal(description)}, "
        "OWNER = CURRENT_USER(), UPDATED_AT = CURRENT_TIMESTAMP(), "
        f"IS_DEFAULT = {'TRUE' if use_as_default else 'IS_DEFAULT'} "
        "WHEN NOT MATCHED THEN INSERT (SOURCE_DATABASE, SCHEMA_NAME, TABLE_NAME, "
        "GEOM_COLUMN, STYLE_NAME, QML, SLD, DESCRIPTION, OWNER, UPDATED_AT, IS_DEFAULT) "
        f"VALUES ({database}, {schema_name}, {table_name}, {geom}, "
        f"{quote_literal(name)}, {quote_literal(qml)}, {quote_literal(sld)}, "
        f"{quote_literal(description)}, CURRENT_USER(), CURRENT_TIMESTAMP(), "
        f"{'TRUE' if use_as_default else 'FALSE'})"
    )
    return statements


def select_default_sql(location: str, identity: Sequence[str]) -> str:
    return (
        f"SELECT {_SELECT_COLUMNS}, QML FROM {qualify(location, STYLES_TABLE)} "
        f"WHERE {_identity(*identity)} AND IS_DEFAULT ORDER BY UPDATED_AT DESC LIMIT 1"
    )


def select_named_sql(location: str, identity: Sequence[str], name: str) -> str:
    return (
        f"SELECT {_SELECT_COLUMNS}, QML FROM {qualify(location, STYLES_TABLE)} "
        f"WHERE {_identity(*identity)} AND STYLE_NAME = {quote_literal(validate_style_name(name))}"
    )


def select_by_id_sql(location: str, identity: Sequence[str], style_id: str) -> str:
    return (
        f"SELECT {_SELECT_COLUMNS}, QML FROM {qualify(location, STYLES_TABLE)} "
        f"WHERE {_identity(*identity)} AND ID = {_style_id(style_id)}"
    )


def list_sql(location: str, identity: Sequence[str]) -> str:
    return (
        f"SELECT {_SELECT_COLUMNS} FROM {qualify(location, STYLES_TABLE)} "
        f"WHERE {_identity(*identity)} ORDER BY IS_DEFAULT DESC, UPDATED_AT DESC"
    )


def delete_sql(location: str, identity: Sequence[str], style_id: str) -> str:
    return (
        f"DELETE FROM {qualify(location, STYLES_TABLE)} "
        f"WHERE {_identity(*identity)} AND ID = {_style_id(style_id)}"
    )


def _style_id(style_id: str) -> int:
    try:
        return int(str(style_id).strip())
    except ValueError:
        raise ValueError(f"Invalid style id {style_id!r}.") from None


# --- Store ------------------------------------------------------------------


def _record(row, with_qml: bool = False) -> StyleRecord:
    return StyleRecord(
        style_id=str(row[0]),
        name=row[1] or "",
        description=row[2] or "",
        owner=row[3] or "",
        updated_at=row[4] or "",
        is_default=bool(row[5]),
        qml=(row[6] or "") if with_qml and len(row) > 6 else "",
    )


class StyleStore:
    """Reads and writes shared styles for one table through ``execute(sql) -> rows``."""

    def __init__(
        self,
        execute: Callable[[str], list],
        location: str,
        source_database: str,
        schema_name: str,
        table_name: str,
        geom_column: str,
    ):
        self._execute = execute
        self._location = location
        self._identity = (source_database, schema_name, table_name, geom_column)

    def save(self, name, qml, sld="", description="", use_as_default=False) -> None:
        for statement in save_statements(
            self._location, self._identity, name, qml, sld, description, use_as_default
        ):
            self._execute(statement)

    def _fetch_one(self, sql: str) -> Optional[StyleRecord]:
        rows = self._execute(sql)
        if not rows:
            return None
        record = _record(rows[0], with_qml=True)
        validate_qml(record.qml)  # never hand back anything but a plain style
        return record

    def default(self) -> Optional[StyleRecord]:
        return self._fetch_one(select_default_sql(self._location, self._identity))

    def named(self, name: str) -> Optional[StyleRecord]:
        return self._fetch_one(select_named_sql(self._location, self._identity, name))

    def by_id(self, style_id: str) -> Optional[StyleRecord]:
        return self._fetch_one(select_by_id_sql(self._location, self._identity, style_id))

    def list(self) -> List[StyleRecord]:
        return [_record(r) for r in self._execute(list_sql(self._location, self._identity))]

    def exists(self, style_id: str) -> bool:
        return any(r.style_id == str(_style_id(style_id)) for r in self.list())

    def delete(self, style_id: str) -> None:
        self._execute(delete_sql(self._location, self._identity, style_id))
