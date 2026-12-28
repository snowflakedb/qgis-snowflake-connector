"""Time-window / equipment / survey-date filters for large tables (no QGIS).

A *window* is a small dict stored percent-encoded as JSON in the layer URI
(``window=...``) so project files reopen with the same filter::

    {"kind": "gps",  "time_column": "TS", "start": "2026-01-05 06:00:00",
     "end": "2026-01-05 12:00:00", "equipment_column": "TRUCK",
     "equipment": ["T01", "T02"]}
    {"kind": "topo", "time_column": "SURVEY_DATE", "start": "2026-01-05",
     "end": "2026-01-05"}

GPS windows must be bounded and short (a full day is refused) so a pan or zoom
in map-extent mode can never scan an unbounded span of pings. Longer spans are
served as server-side square-grid bins instead.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote

try:
    from ...helpers.limits import DEFAULT_ROW_LIMIT
    from ...helpers.sql import quote_literal
except ImportError:  # pragma: no cover - tests import ``local_grid`` top-level
    from helpers.limits import DEFAULT_ROW_LIMIT
    from helpers.sql import quote_literal

KIND_GPS = "gps"
KIND_TOPO = "topo"

MAX_RAW_WINDOW_HOURS = 12
MAX_BINNED_WINDOW_DAYS = 31
MAX_EQUIPMENT_IDS = 200

# Plain extent mode on a time-stamped table loads the whole table in the
# current extent with no time filter. Callers must show this confirmation.
PLAIN_LOAD_CONFIRMATION = (
    "Plain map-extent loading has no time window. The whole table will be "
    "queried for every pan and zoom in the current extent. Prefer a live "
    "window, a local cache, or server-side bins for GPS tables."
)

# Local window-cache housekeeping defaults (bytes / days).
DEFAULT_CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_CACHE_MAX_AGE_DAYS = 30

_TIME_TYPES = ("TIMESTAMP", "DATETIME")
_DATE_TYPES = ("DATE",) + _TIME_TYPES
_NUMERIC_TYPES = ("NUMBER", "FIXED", "REAL", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "INT")


def _q(name: str) -> str:
    """Always double-quote: names come verbatim from the catalog."""
    return '"' + name.replace('"', '""') + '"'


def classify_columns(
    columns: Sequence[Tuple[str, str]],
) -> Dict[str, List[str]]:
    """Group ``(name, data_type)`` pairs: ``time``, ``date``, ``numeric``, ``other``."""
    groups: Dict[str, List[str]] = {"time": [], "date": [], "numeric": [], "other": []}
    for name, data_type in columns:
        upper = (data_type or "").upper()
        if any(upper.startswith(t) for t in _TIME_TYPES):
            groups["time"].append(name)
        if any(upper.startswith(t) for t in _DATE_TYPES):
            groups["date"].append(name)
        elif any(t in upper for t in _NUMERIC_TYPES):
            groups["numeric"].append(name)
        else:
            groups["other"].append(name)
    return groups


# --- URI (de)serialisation --------------------------------------------------


def encode_window(window: Dict[str, Any]) -> str:
    return quote(json.dumps(window, sort_keys=True, separators=(",", ":")), safe="")


def parse_window(raw: Any) -> Dict[str, Any]:
    """Decode a stored window; malformed input yields an empty dict."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(unquote(str(raw)))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def set_uri_window(uri: str, window: Optional[Dict[str, Any]]) -> str:
    """Return ``uri`` with ``window=`` replaced or removed."""
    cleaned = re.sub(r"(?:^|\s)window=[^\s]*", "", uri or "").strip()
    if not window:
        return cleaned
    return f"{cleaned} window={encode_window(window)}".strip()


# --- validation ----------------------------------------------------------------


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("T", " "))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is None else None


def _normalize_time(value: str) -> str:
    return _parse_time(value).isoformat(sep=" ")  # type: ignore[union-attr]


def validate_window(
    window: Dict[str, Any], max_hours: Optional[float] = MAX_RAW_WINDOW_HOURS
) -> Optional[str]:
    """Return an error message, or ``None`` when the window is usable.

    ``max_hours`` caps a GPS window (``None`` = no cap, used for binning).
    """
    if not isinstance(window, dict) or not window:
        return "No window is defined."
    kind = window.get("kind")
    if kind not in (KIND_GPS, KIND_TOPO):
        return f"Unknown window kind: {kind!r}."
    column = window.get("time_column")
    if not isinstance(column, str) or not column:
        return "A time/date column is required."

    start = _parse_time(window.get("start"))
    end = _parse_time(window.get("end"))
    if start is None or end is None:
        what = "survey date" if kind == KIND_TOPO else "start and end time"
        return f"A {what} is required; loading without a window is refused."

    if kind == KIND_TOPO:
        if start.date() != end.date():
            return "A topo window covers a single survey date."
    else:
        if end <= start:
            return "The window end must be after its start."
        hours = (end - start).total_seconds() / 3600
        if max_hours is not None and hours > max_hours:
            return (
                f"A raw GPS window may span at most {max_hours:g} hours "
                f"(requested {hours:.4f}). Use server-side bins for longer spans."
            )

    equipment = window.get("equipment") or []
    if equipment:
        eq_column = window.get("equipment_column")
        if not isinstance(eq_column, str) or not eq_column:
            return "An equipment column is required when equipment ids are given."
        if not isinstance(equipment, list) or not all(
            isinstance(e, str) and e for e in equipment
        ):
            return "Equipment ids must be non-empty strings."
        if len(equipment) > MAX_EQUIPMENT_IDS:
            return f"At most {MAX_EQUIPMENT_IDS} equipment ids are supported."
    return None


def live_window_notice(window: Optional[Dict[str, Any]]) -> Optional[str]:
    """Warn that a live GPS window layer is capped at ``DEFAULT_ROW_LIMIT`` rows.

    Returns ``None`` for topo, empty, or missing windows. The convert task cannot
    cheaply know the real row count, so every GPS live window gets this notice.
    """
    if not isinstance(window, dict) or window.get("kind") != KIND_GPS:
        return None
    return (
        f"The live view shows at most {DEFAULT_ROW_LIMIT:,} rows, so longer or "
        "denser GPS windows may be incomplete. For an exact result, load the "
        "window with the local cache option."
    )


def sanitize_topo_settings(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Clamp topo layer settings: elevation label field, scale limit, simplify px."""
    settings: Dict[str, Any] = {}
    column = raw.get("elevation_column")
    if isinstance(column, str) and column:
        settings["elevation_column"] = column
    try:
        min_scale = int(raw.get("min_scale") or 0)
    except (TypeError, ValueError):
        min_scale = 0
    settings["min_scale"] = max(0, min(min_scale, 10_000_000))
    try:
        simplify = float(raw.get("simplify_px") or 0.0)
    except (TypeError, ValueError):
        simplify = 0.0
    settings["simplify_px"] = max(0.0, min(simplify, 10.0))
    return settings


def normalize_window(window: Dict[str, Any]) -> Dict[str, Any]:
    """Copy with times normalised to ``YYYY-MM-DD HH:MM:SS`` (call after validate)."""
    result = dict(window)
    for key in ("start", "end"):
        if result.get(key):
            result[key] = _normalize_time(result[key])
    return result


# --- SQL ---------------------------------------------------------------------


def window_predicates(window: Dict[str, Any]) -> List[str]:
    """WHERE fragments for a *validated* window (columns quoted, values escaped)."""
    if not window:
        return []
    column = _q(window["time_column"])
    start = quote_literal(_normalize_time(window["start"]))
    end = quote_literal(_normalize_time(window["end"]))
    if window["kind"] == KIND_TOPO:
        clauses = [f"TO_DATE({column}) = TO_DATE({start})"]
    else:
        clauses = [
            f"{column} >= TO_TIMESTAMP_NTZ({start})",
            f"{column} < TO_TIMESTAMP_NTZ({end})",
        ]
    equipment = window.get("equipment") or []
    if equipment:
        ids = ", ".join(quote_literal(e) for e in equipment)
        clauses.append(f"{_q(window['equipment_column'])} IN ({ids})")
    return clauses


def window_sql_clause(window: Dict[str, Any]) -> str:
    """``" and a and b"`` suffix for an existing WHERE, or ``""`` without a window."""
    return "".join(f" and {p}" for p in window_predicates(window))


def build_binning_sql(
    from_clause: str,
    geom_column: str,
    bin_size: float,
    srid: int,
    window: Dict[str, Any],
) -> str:
    """Square-grid aggregation on X/Y of point GEOMETRY (H3 is unusable on SRID 0).

    Output columns: ``BIN_X``/``BIN_Y`` (cell origin), ``PING_COUNT`` and
    ``CELL`` (square polygon GEOMETRY in ``srid``).
    """
    size = float(bin_size)
    if not math.isfinite(size) or size <= 0:
        raise ValueError("Bin size must be a positive number.")
    error = validate_window(window, max_hours=None)
    if error:
        raise ValueError(error)
    if window["kind"] == KIND_GPS:
        span = _parse_time(window["end"]) - _parse_time(window["start"])
        if span.total_seconds() > MAX_BINNED_WINDOW_DAYS * 86400:
            raise ValueError(
                f"A binned window may span at most {MAX_BINNED_WINDOW_DAYS} days."
            )
    geom = _q(geom_column)
    where = " and ".join([f"{geom} IS NOT NULL"] + window_predicates(window))
    s = repr(size)
    corners = (
        "x0 || ' ' || y0 || ',' || x1 || ' ' || y0 || ',' || x1 || ' ' || y1"
        " || ',' || x0 || ' ' || y1 || ',' || x0 || ' ' || y0"
    )
    return (
        "SELECT BIN_X, BIN_Y, PING_COUNT, "  # nosec B608 - from_clause is pre-quoted by the caller; identifiers quoted, values escaped
        f"ST_GEOMETRYFROMWKT('POLYGON((' || {corners} || '))', {int(srid)}) AS CELL "
        "FROM (SELECT BIN_X, BIN_Y, PING_COUNT, "
        "BIN_X::VARCHAR AS x0, BIN_Y::VARCHAR AS y0, "
        f"(BIN_X + {s})::VARCHAR AS x1, (BIN_Y + {s})::VARCHAR AS y1 "
        f"FROM (SELECT FLOOR(ST_X({geom}) / {s}) * {s} AS BIN_X, "
        f"FLOOR(ST_Y({geom}) / {s}) * {s} AS BIN_Y, COUNT(*) AS PING_COUNT "
        f"FROM {from_clause} WHERE {where} GROUP BY 1, 2))"
    )


# --- local cache ---------------------------------------------------------------


def window_cache_key(
    connection_name: str,
    schema: str,
    table: str,
    geom_column: str,
    geometry_type: str,
    window: Dict[str, Any],
) -> str:
    """Stable 16-hex key: same table + window (+ geometry family) = same file."""
    payload = json.dumps(
        [
            connection_name,
            schema,
            table,
            geom_column,
            geometry_type,
            normalize_window(window),
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def cache_file_name(table: str, key: str, extension: str = "gpkg") -> str:
    safe = re.sub(r"[^A-Za-z0-9_]+", "_", table).strip("_") or "layer"
    return f"{safe}_{key}.{extension}"


def cache_select_sql(
    from_clause: str,
    geom_column: str,
    window: Dict[str, Any],
    row_cap: int,
    geometry_types: Sequence[str] = (),
) -> str:
    """Rows of one window plus ``__SF_WKB`` (WKB of the geometry) for caching.

    ``geometry_types`` restricts a mixed-family column to one layer's types.
    """
    geom = _q(geom_column)
    clauses = [f"t.{geom} IS NOT NULL"] + window_predicates(window)
    if geometry_types:
        in_list = ", ".join(quote_literal(t) for t in geometry_types)
        clauses.append(f"ST_ASGEOJSON(t.{geom}):type::string IN ({in_list})")
    return (
        f"SELECT t.*, ST_ASWKB(t.{geom}) AS \"__SF_WKB\" "  # nosec B608 - from_clause pre-quoted; identifiers quoted, values escaped
        f"FROM {from_clause} t WHERE " + " and ".join(clauses) + f" LIMIT {int(row_cap)}"
    )


def plain_load_needs_confirmation(has_time_or_date_column: bool) -> bool:
    """True when plain extent mode on a stamped table needs an explicit OK."""
    return bool(has_time_or_date_column)


# --- cache eviction (pure; callers supply file stats) ---------------------


def select_cache_evictions(
    files: Sequence[Dict[str, Any]],
    *,
    max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
    max_age_days: float = DEFAULT_CACHE_MAX_AGE_DAYS,
    now: Optional[float] = None,
) -> List[str]:
    """Return paths to delete: too old first, then oldest until under the size cap.

    Each entry is ``{"path": str, "size": int, "mtime": float}`` (unix seconds).
    """
    import time as _time

    now_ts = float(now if now is not None else _time.time())
    age_limit = float(max_age_days) * 86400 if max_age_days and max_age_days > 0 else None
    max_size = int(max_bytes) if max_bytes and max_bytes > 0 else None

    victims: List[str] = []
    remaining: List[Dict[str, Any]] = []
    for entry in files:
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            continue
        size = int(entry.get("size") or 0)
        mtime = float(entry.get("mtime") or 0)
        if age_limit is not None and (now_ts - mtime) > age_limit:
            victims.append(path)
            continue
        remaining.append({"path": path, "size": size, "mtime": mtime})

    remaining.sort(key=lambda e: e["mtime"])  # oldest first
    total = sum(e["size"] for e in remaining)
    if max_size is not None:
        for entry in remaining:
            if total <= max_size:
                break
            victims.append(entry["path"])
            total -= entry["size"]
    return victims

