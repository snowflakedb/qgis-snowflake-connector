"""Snowflake-backed project storage logic (no QGIS imports).

Projects are ``.qgz`` files on the ``QGIS_PROJECTS`` stage, tracked by a small
``QGIS_PROJECT_CATALOG`` table. The stage file name is a random id, so renaming
a project only touches the catalog. Project URIs carry the connection *name*
and the sharing location, never credentials::

    snowflake://<connection>/<database>/<schema>/<project name>
"""

from __future__ import annotations

import io
import os
import re
import secrets
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote

try:
    from ...helpers.sql import quote_literal
except ImportError:  # pragma: no cover - plain-Python test import path
    from helpers.sql import quote_literal

from .location import PROJECTS_CATALOG, PROJECTS_STAGE, parse_location, qualify

SCHEME = "snowflake"
MAX_PROJECT_BYTES = 100_000_000
MAX_NAME_CHARS = 128

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# --- URIs -------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectUri:
    connection: str
    database: str
    schema: str
    name: str = ""  # empty for a folder-style URI used to list projects

    @property
    def location(self) -> str:
        return f"{self.database}.{self.schema}"


def validate_project_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise ValueError("Enter a project name.")
    if len(name) > MAX_NAME_CHARS or _CONTROL.search(name) or "/" in name:
        raise ValueError(
            f"Project names are at most {MAX_NAME_CHARS} characters, "
            "with no '/' or control characters."
        )
    return name


def build_uri(connection: str, location: str, name: str = "") -> str:
    database, schema = parse_location(location)
    if not connection or "/" in connection:
        raise ValueError("Invalid connection name.")
    uri = f"{SCHEME}://{quote(connection, safe='')}/{database}/{schema}"
    if name:
        uri += "/" + quote(validate_project_name(name), safe="")
    return uri


def parse_uri(uri: str) -> ProjectUri:
    prefix = f"{SCHEME}://"
    if not (uri or "").startswith(prefix):
        raise ValueError(f"Not a snowflake:// project URI: {uri!r}")
    parts = uri[len(prefix):].split("/")
    if len(parts) not in (3, 4):
        raise ValueError(f"Invalid project URI: {uri!r}")
    connection = unquote(parts[0])
    database, schema = parse_location(f"{parts[1]}.{parts[2]}")
    name = validate_project_name(unquote(parts[3])) if len(parts) == 4 and parts[3] else ""
    if not connection:
        raise ValueError(f"Invalid project URI: {uri!r}")
    return ProjectUri(connection, database, schema, name)


# --- Hygiene ----------------------------------------------------------------

_SECRET_PATTERN = re.compile(
    r"\b(password|passwd|pwd|passphrase|token|secret|api_?key|access_?key|"
    r"private_?key|x-amz-signature|x-amz-credential|x-amz-security-token|signature)"
    r"\s*=\s*(?:&apos;|&quot;|['\"])?([^\s&\"'<>;]+)",
    re.IGNORECASE,
)
_AUTHCFG = re.compile(r"\bauthcfg=([A-Za-z0-9]+)")


class ProjectSecretsError(ValueError):
    """The project holds credentials or signed URLs and must not be shared."""


def find_secrets(project_xml: str) -> List[str]:
    """Names of credential-like settings found in the project XML (values never returned)."""
    return sorted({m.group(1).lower() for m in _SECRET_PATTERN.finditer(project_xml)})


def rewrite_authcfg(project_xml: str, resolve: Callable[[str], Optional[str]]) -> str:
    """Replace ``authcfg=<id>`` with ``connection_name=<alias>`` where the id resolves.

    Auth config ids are machine specific, so a shared project must name the
    connection instead; a colleague opens it with a same-named connection.
    Ids that do not resolve (other plugins' layers) are left alone.
    """
    from xml.sax.saxutils import escape

    def swap(match: "re.Match") -> str:
        alias = resolve(match.group(1))
        return f"connection_name={escape(alias)}" if alias else match.group(0)

    return _AUTHCFG.sub(swap, project_xml)


def sanitize_project_bytes(
    data: bytes, resolve_authcfg: Callable[[str], Optional[str]]
) -> bytes:
    """Reject projects with secrets; make connection references portable.

    Accepts a ``.qgz`` (zip) or a plain ``.qgs``. Raises ``ProjectSecretsError``
    when credentials or signed URLs are present.
    """
    if len(data) > MAX_PROJECT_BYTES:
        raise ValueError(f"The project is larger than {MAX_PROJECT_BYTES // 1_000_000} MB.")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        text = data.decode("utf-8")
        _reject_secrets(text)
        return rewrite_authcfg(text, resolve_authcfg).encode("utf-8")
    source = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            content = source.read(info.filename)
            if info.filename.lower().endswith(".qgs"):
                text = content.decode("utf-8")
                _reject_secrets(text)
                content = rewrite_authcfg(text, resolve_authcfg).encode("utf-8")
            target.writestr(info.filename, content)
    return out.getvalue()


def _reject_secrets(text: str) -> None:
    found = find_secrets(text)
    if found:
        raise ProjectSecretsError(
            "This project contains credentials or signed URLs "
            f"({', '.join(found)}). Remove them (use saved connections and "
            "snowflake-imagery:// layers) before sharing."
        )


# --- Write check ------------------------------------------------------------

WRITE_NEW = "new"
WRITE_OK = "ok"
WRITE_STALE = "stale"
WRITE_EXISTS = "exists"


def check_write(existing_updated_at: Optional[str], opened_updated_at: Optional[str]) -> str:
    """Optimistic-concurrency decision for saving a project.

    ``existing_updated_at`` is the catalog value now (None if the name is free);
    ``opened_updated_at`` is the value seen when this session read the project.
    """
    if existing_updated_at is None:
        return WRITE_NEW
    if opened_updated_at is None:
        return WRITE_EXISTS  # exists, but this session never opened it
    return WRITE_OK if existing_updated_at == opened_updated_at else WRITE_STALE


# --- SQL --------------------------------------------------------------------


def setup_statements(location: str) -> List[str]:
    """DDL for the project stage and catalog. Run only after user confirmation."""
    database, schema = parse_location(location)
    return [
        f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}",
        f"CREATE STAGE IF NOT EXISTS {qualify(location, PROJECTS_STAGE)} "
        "ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE')",
        f"CREATE TABLE IF NOT EXISTS {qualify(location, PROJECTS_CATALOG)} (\n"
        "  PROJECT_NAME VARCHAR NOT NULL PRIMARY KEY,\n"
        "  FILE_ID VARCHAR NOT NULL,\n"
        "  OWNER VARCHAR,\n"
        "  SIZE_BYTES NUMBER,\n"
        "  UPDATED_AT TIMESTAMP_NTZ\n"
        ")",
    ]


_COLUMNS = "FILE_ID, OWNER, SIZE_BYTES, TO_VARCHAR(UPDATED_AT)"


def select_sql(location: str, name: str) -> str:
    return (
        f"SELECT {_COLUMNS} FROM {qualify(location, PROJECTS_CATALOG)} "
        f"WHERE PROJECT_NAME = {quote_literal(name)}"
    )


def list_sql(location: str) -> str:
    return (
        f"SELECT PROJECT_NAME FROM {qualify(location, PROJECTS_CATALOG)} "
        "ORDER BY PROJECT_NAME"
    )


def upsert_sql(location: str, name: str, file_id: str, size_bytes: int) -> str:
    catalog = qualify(location, PROJECTS_CATALOG)
    return (
        f"MERGE INTO {catalog} t USING (SELECT {quote_literal(name)} AS PROJECT_NAME) s "
        "ON t.PROJECT_NAME = s.PROJECT_NAME "
        f"WHEN MATCHED THEN UPDATE SET OWNER = CURRENT_USER(), SIZE_BYTES = {int(size_bytes)}, "
        "UPDATED_AT = CURRENT_TIMESTAMP() "
        "WHEN NOT MATCHED THEN INSERT (PROJECT_NAME, FILE_ID, OWNER, SIZE_BYTES, UPDATED_AT) "
        f"VALUES ({quote_literal(name)}, {quote_literal(file_id)}, CURRENT_USER(), "
        f"{int(size_bytes)}, CURRENT_TIMESTAMP())"
    )


def delete_sql(location: str, name: str) -> str:
    return (
        f"DELETE FROM {qualify(location, PROJECTS_CATALOG)} "
        f"WHERE PROJECT_NAME = {quote_literal(name)}"
    )


def rename_sql(location: str, old: str, new: str) -> str:
    return (
        f"UPDATE {qualify(location, PROJECTS_CATALOG)} SET PROJECT_NAME = {quote_literal(new)}, "
        f"UPDATED_AT = CURRENT_TIMESTAMP() WHERE PROJECT_NAME = {quote_literal(old)}"
    )


# --- Stage ------------------------------------------------------------------


class SnowflakeStage:
    """``PUT`` / ``GET`` / ``REMOVE`` on the projects stage through ``execute``."""

    def __init__(self, execute: Callable[[str], list], location: str):
        self._execute = execute
        self._stage = "@" + qualify(location, PROJECTS_STAGE)

    @staticmethod
    def _file_url(path: str) -> str:
        return "file://" + path.replace("\\", "/")

    def put(self, local_path: str) -> None:
        self._execute(
            f"PUT {quote_literal(self._file_url(local_path))} {self._stage} "
            "AUTO_COMPRESS = FALSE OVERWRITE = TRUE"
        )

    def get(self, file_name: str, dest_dir: str) -> str:
        self._execute(
            f"GET {quote_literal(self._stage + '/' + file_name)} "
            f"{quote_literal(self._file_url(dest_dir.rstrip(os.sep) + '/'))}"
        )
        return os.path.join(dest_dir, file_name)

    def remove(self, file_name: str) -> None:
        self._execute(f"REMOVE {quote_literal(self._stage + '/' + file_name)}")


# --- Store ------------------------------------------------------------------


@dataclass
class ProjectInfo:
    name: str
    file_id: str
    owner: str
    size_bytes: int
    updated_at: str


class ProjectStore:
    """Catalog + stage operations for one sharing location.

    ``stage`` needs ``put(local_path)``, ``get(file_name, dest_dir) -> path`` and
    ``remove(file_name)``; ``SnowflakeStage`` is the real one, tests use a folder.
    """

    def __init__(self, execute: Callable[[str], list], stage, location: str):
        self._execute = execute
        self._stage = stage
        self._location = location

    @staticmethod
    def _file_name(file_id: str) -> str:
        return f"{file_id}.qgz"

    def info(self, name: str) -> Optional[ProjectInfo]:
        rows = self._execute(select_sql(self._location, validate_project_name(name)))
        if not rows:
            return None
        file_id, owner, size, updated = rows[0]
        return ProjectInfo(name, file_id, owner or "", int(size or 0), updated or "")

    def list(self) -> List[str]:
        return [r[0] for r in self._execute(list_sql(self._location))]

    def read(self, name: str) -> Tuple[bytes, ProjectInfo]:
        info = self.info(name)
        if info is None:
            raise FileNotFoundError(f"No shared project named {name!r}.")
        with tempfile.TemporaryDirectory() as folder:
            path = self._stage.get(self._file_name(info.file_id), folder)
            with open(path, "rb") as handle:
                return handle.read(), info

    def write(self, name: str, data: bytes) -> ProjectInfo:
        """Upload ``data`` and update the catalog. Callers run ``check_write`` first."""
        name = validate_project_name(name)
        existing = self.info(name)
        file_id = existing.file_id if existing else secrets.token_hex(8)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, self._file_name(file_id))
            with open(path, "wb") as handle:
                handle.write(data)
            self._stage.put(path)
        self._execute(upsert_sql(self._location, name, file_id, len(data)))
        return self.info(name)

    def remove(self, name: str) -> bool:
        info = self.info(name)
        if info is None:
            return False
        self._execute(delete_sql(self._location, name))
        self._stage.remove(self._file_name(info.file_id))
        return True

    def rename(self, old: str, new: str) -> bool:
        new = validate_project_name(new)
        if self.info(old) is None or self.info(new) is not None:
            return False
        self._execute(rename_sql(self._location, validate_project_name(old), new))
        return True


# Versions this session has opened, so a later save can detect a stale overwrite.
OPENED: Dict[str, str] = {}
