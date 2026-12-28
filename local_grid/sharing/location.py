"""The per-connection Snowflake location (``DB.SCHEMA``) for shared objects.

Pure helpers: no QGIS imports. Objects live in this schema:

- table ``QGIS_LAYER_STYLES``        shared layer styles
- stage ``QGIS_PROJECTS``            ``.qgz`` project files
- table ``QGIS_PROJECT_CATALOG``     project names, owners, update times
"""

from __future__ import annotations

import re
from typing import Tuple

STYLES_TABLE = "QGIS_LAYER_STYLES"
PROJECTS_STAGE = "QGIS_PROJECTS"
PROJECTS_CATALOG = "QGIS_PROJECT_CATALOG"

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def parse_location(location: str) -> Tuple[str, str]:
    """Split ``DB.SCHEMA`` into validated simple identifiers."""
    parts = (location or "").strip().split(".")
    if len(parts) != 2 or not all(_IDENT.match(p) for p in parts):
        raise ValueError(
            "The sharing location must look like DATABASE.SCHEMA "
            "(letters, digits, _ and $ only)."
        )
    return parts[0], parts[1]


def qualify(location: str, name: str) -> str:
    database, schema = parse_location(location)
    return f"{database}.{schema}.{name}"
