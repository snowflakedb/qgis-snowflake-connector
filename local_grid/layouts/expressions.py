"""QGIS expression strings and file names for the blast atlas (no QGIS imports)."""

from __future__ import annotations

import re
from typing import Iterable, List, Optional

_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9_.-]+")


def quote_field(name: str) -> str:
    """Double-quoted QGIS field reference."""
    if not isinstance(name, str) or not name:
        raise ValueError("Blast id field is required.")
    return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def page_name_expression(field: str) -> str:
    """Atlas page name: the blast id as text."""
    return f"to_string({quote_field(field)})"


def filename_expression(field: str) -> str:
    """Atlas output file name (without extension), one per blast id."""
    safe = f"regexp_replace(to_string({quote_field(field)}), '[^A-Za-z0-9_.-]+', '_')"
    return f"'blast_' || {safe}"


def sort_expression(field: str) -> str:
    return quote_field(field)


def parse_blast_ids(text: str) -> List[str]:
    """Split a comma/newline separated list; blank entries are dropped."""
    seen: List[str] = []
    for part in re.split(r"[,\n]", text or ""):
        value = part.strip()
        if value and value not in seen:
            seen.append(value)
    return seen


def filter_expression(field: str, blast_ids: Iterable[str]) -> Optional[str]:
    """Atlas feature filter for the given ids, or ``None`` for all features."""
    ids = [str(v) for v in blast_ids if str(v) != ""]
    if not ids:
        return None
    values = ", ".join(_literal(v) for v in ids)
    return f"to_string({quote_field(field)}) IN ({values})"


def safe_filename(value: str) -> str:
    """Python-side equivalent of ``filename_expression`` for a single id."""
    return "blast_" + _UNSAFE_FILENAME.sub("_", str(value))
