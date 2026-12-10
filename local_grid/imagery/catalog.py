"""Per-connection imagery catalog (pure; no QGIS, no secrets).

Each item is one acquisition date for a site. The catalog is stored in
QSettings as JSON (the QGIS side reads/writes through helpers here).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urlparse

KIND_FILE = "file"
KIND_ARCGIS = "arcgis"
KIND_STAGE = "stage"
KINDS = (KIND_FILE, KIND_ARCGIS, KIND_STAGE)

SCHEME = "snowflake-imagery"


@dataclass
class ImageryItem:
    """One dated site image."""

    id: str
    site: str
    acquisition_date: str  # YYYY-MM-DD
    kind: str
    location: str  # path, URL, or stage object key / catalog row id
    srid: Optional[int] = None
    crs_wkt: str = ""
    title: str = ""
    connection_name: str = ""
    # Source C only: qualified catalog table and stage name (no secrets).
    catalog_table: str = ""
    stage_name: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def label(self) -> str:
        base = self.title or self.site or self.id
        return f"{base} ({self.acquisition_date})"


def new_item_id() -> str:
    return uuid.uuid4().hex[:12]


def _parse_date(value: Any) -> Optional[date]:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def validate_item(raw: Dict[str, Any]) -> Optional[str]:
    """Return an error message, or ``None`` when the item is usable."""
    if not isinstance(raw, dict):
        return "Imagery item must be an object."
    kind = raw.get("kind")
    if kind not in KINDS:
        return f"Unknown imagery kind: {kind!r}."
    location = raw.get("location")
    if not isinstance(location, str) or not location.strip():
        return "A location (path, URL or stage key) is required."
    if _parse_date(raw.get("acquisition_date")) is None:
        return "An acquisition date (YYYY-MM-DD) is required."
    site = raw.get("site")
    if not isinstance(site, str) or not site.strip():
        return "A site name is required."
    if kind == KIND_FILE:
        loc = location.strip()
        if loc.startswith(("http://", "https://")):
            parsed = urlparse(loc)
            if not parsed.netloc:
                return "HTTPS imagery URL is incomplete."
        elif loc.startswith("/vsi"):
            pass
        # local paths are accepted as-is; existence is checked at add time
    if kind == KIND_ARCGIS:
        if not location.strip().lower().startswith("http"):
            return "ArcGIS imagery needs an ImageServer or WMTS URL."
    if kind == KIND_STAGE:
        if not (raw.get("catalog_table") and raw.get("stage_name")):
            return "Stage imagery needs catalog_table and stage_name."
    srid = raw.get("srid")
    if srid is not None and srid != "":
        try:
            int(srid)
        except (TypeError, ValueError):
            return "srid must be an integer when set."
    return None


def normalize_item(raw: Dict[str, Any], connection_name: str = "") -> ImageryItem:
    """Build a validated ``ImageryItem`` (raises ``ValueError`` on bad input)."""
    error = validate_item(raw)
    if error:
        raise ValueError(error)
    item_id = raw.get("id") or new_item_id()
    if not isinstance(item_id, str) or not item_id:
        item_id = new_item_id()
    srid = raw.get("srid")
    srid_int: Optional[int]
    try:
        srid_int = int(srid) if srid is not None and srid != "" else None
    except (TypeError, ValueError):
        srid_int = None
    return ImageryItem(
        id=item_id,
        site=str(raw["site"]).strip(),
        acquisition_date=_parse_date(raw["acquisition_date"]).isoformat(),
        kind=str(raw["kind"]),
        location=str(raw["location"]).strip(),
        srid=srid_int,
        crs_wkt=str(raw.get("crs_wkt") or ""),
        title=str(raw.get("title") or "").strip(),
        connection_name=connection_name or str(raw.get("connection_name") or ""),
        catalog_table=str(raw.get("catalog_table") or "").strip(),
        stage_name=str(raw.get("stage_name") or "").strip(),
        extra=dict(raw.get("extra") or {}) if isinstance(raw.get("extra"), dict) else {},
    )


def item_to_dict(item: ImageryItem) -> Dict[str, Any]:
    data = asdict(item)
    if not data.get("extra"):
        data.pop("extra", None)
    return data


def serialize_catalog(items: Sequence[ImageryItem]) -> str:
    return json.dumps(
        [item_to_dict(i) for i in items],
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_catalog(raw: Any, connection_name: str = "") -> List[ImageryItem]:
    if not raw:
        return []
    if isinstance(raw, list):
        data = raw
    else:
        try:
            data = json.loads(str(raw))
        except ValueError:
            return []
    if not isinstance(data, list):
        return []
    items: List[ImageryItem] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        try:
            items.append(normalize_item(entry, connection_name=connection_name))
        except ValueError:
            continue
    return items


def temporal_range(
    acquisition_date: str, next_date: Optional[str] = None
) -> Tuple[str, str]:
    """Inclusive start / exclusive end ISO dates for one capture.

    When ``next_date`` is missing, the end is the day after acquisition
    (bi-monthly captures still step correctly with the Temporal Controller).
    """
    start = _parse_date(acquisition_date)
    if start is None:
        raise ValueError("Invalid acquisition date.")
    if next_date:
        end = _parse_date(next_date)
        if end is None or end <= start:
            raise ValueError("next_date must be after acquisition_date.")
    else:
        end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def stable_uri(connection_name: str, item_id: str) -> str:
    """Project-safe URI with no secrets: ``snowflake-imagery://conn/item_id``."""
    conn = quote(connection_name or "", safe="")
    iid = quote(item_id or "", safe="")
    return f"{SCHEME}://{conn}/{iid}"


def parse_stable_uri(uri: str) -> Optional[Tuple[str, str]]:
    if not isinstance(uri, str) or not uri.startswith(f"{SCHEME}://"):
        return None
    rest = uri[len(SCHEME) + 3 :]
    if "/" not in rest:
        return None
    conn, item_id = rest.split("/", 1)
    conn = unquote(conn)
    item_id = unquote(item_id.split("?")[0])
    if not conn or not item_id:
        return None
    return conn, item_id


def file_source_path(location: str) -> str:
    """Path QGIS/GDAL should open for a file/HTTPS item."""
    loc = (location or "").strip()
    if loc.startswith(("http://", "https://")) and not loc.startswith("/vsicurl/"):
        return f"/vsicurl/{loc}"
    return loc


def looks_like_cog_or_has_overviews_hint(path: str) -> str:
    """Return a user-facing hint when overviews are likely missing, else ``\"\"``."""
    lower = path.lower()
    if lower.endswith(".tif") or lower.endswith(".tiff"):
        if "cog" in lower or lower.endswith(".cog.tif") or lower.endswith(".cog.tiff"):
            return ""
        return (
            "This looks like a plain GeoTIFF. Build overviews "
            "(gdaladdo) or convert to a Cloud Optimized GeoTIFF for smooth pan/zoom."
        )
    return ""


def arcgis_layer_source(
    location: str, service_hint: str = ""
) -> Tuple[str, str]:
    """Return ``(uri, provider_key)`` for ArcGIS ImageServer / WMTS / MapServer."""
    url = (location or "").strip()
    lower = url.lower()
    hint = (service_hint or "").lower()
    if "wmts" in lower or hint == "wmts":
        if "url=" not in lower:
            url = f"url={url}&format=image/png"
        return url, "wms"
    if not lower.startswith("url="):
        url = f"url={url}"
    return url, "arcgismapserver"
