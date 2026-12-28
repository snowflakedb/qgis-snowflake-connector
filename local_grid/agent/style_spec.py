"""Validated layer-style vocabulary for agent results (no QGIS imports).

Only four renderer modes exist: ``single``, ``categorized``, ``graduated`` and
``diverging``. A style is a small plain dict; nothing the model returns is ever
executed. Cowork/agent ``map_spec`` payloads are converted into this
vocabulary on a best-effort basis and fall back to a single symbol.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence

MODES = ("single", "categorized", "graduated", "diverging")
RAMPS = ("viridis", "blues", "greens", "reds", "spectral")
DIVERGING_RAMPS = ("rdbu", "rdylgn", "spectral")
DEFAULT_COLOR = "#3388ff"
# Colour-blind safe neutral class for diverging styles with a tolerance band.
DEFAULT_NEUTRAL_COLOR = "#bdbdbd"
DEFAULT_CLASSES = 5
MIN_CLASSES = 2
MAX_CLASSES = 12

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")

_CATEGORICAL_HINTS = ("category", "categorical", "ordinal", "nominal", "discrete")
_GRADUATED_HINTS = (
    "quantize", "quantile", "linear", "sequential", "continuous", "threshold",
)
_DIVERGING_HINTS = ("diverging",)
_FIELD_KEYS = ("colorColumn", "colorBy", "colorField", "fillColorColumn", "color")
_SCALE_KEYS = ("colorScale", "colorScaleType", "scale", "colorType")
_FIXED_COLOR_KEYS = ("fillColor", "fixedColor", "color")
_TOLERANCE_KEYS = ("tolerance", "neutralTolerance", "deadband")


def default_style() -> Dict[str, Any]:
    return {"mode": "single", "color": DEFAULT_COLOR}


def validate_style_spec(
    spec: Any, field_names: Optional[Sequence[str]] = None
) -> Dict[str, Any]:
    """Return a sanitized style dict or raise ``ValueError``."""
    if not isinstance(spec, dict):
        raise ValueError("Style must be an object.")
    mode = spec.get("mode")
    if mode not in MODES:
        raise ValueError(f"Unknown style mode: {mode!r} (allowed: {', '.join(MODES)}).")

    result: Dict[str, Any] = {"mode": mode}
    color = spec.get("color", DEFAULT_COLOR)
    if not isinstance(color, str) or not _HEX_COLOR.match(color):
        raise ValueError("Style color must be a #RRGGBB hex string.")
    result["color"] = color

    if mode == "single":
        return result

    field = spec.get("field")
    if not isinstance(field, str) or not field:
        raise ValueError(f"Style mode {mode!r} needs a 'field'.")
    if field_names is not None and field not in field_names:
        raise ValueError(f"Style field {field!r} is not a column of the layer.")
    result["field"] = field

    if mode == "categorized":
        return result

    try:
        classes = int(spec.get("classes", DEFAULT_CLASSES))
    except (TypeError, ValueError):
        raise ValueError("Style 'classes' must be an integer.") from None
    if not MIN_CLASSES <= classes <= MAX_CLASSES:
        raise ValueError(
            f"Style 'classes' must be between {MIN_CLASSES} and {MAX_CLASSES}."
        )
    result["classes"] = classes

    allowed = RAMPS if mode == "graduated" else DIVERGING_RAMPS
    ramp = spec.get("ramp", allowed[0])
    if ramp not in allowed:
        raise ValueError(f"Style ramp {ramp!r} is not allowed for {mode} (use {', '.join(allowed)}).")
    result["ramp"] = ramp

    if mode == "diverging":
        try:
            result["center"] = float(spec.get("center", 0.0))
        except (TypeError, ValueError):
            raise ValueError("Style 'center' must be a number.") from None
        try:
            tolerance = float(spec.get("tolerance", 0.0))
        except (TypeError, ValueError):
            raise ValueError("Style 'tolerance' must be a number.") from None
        if not math.isfinite(tolerance) or tolerance < 0:
            raise ValueError("Style 'tolerance' must be a finite number >= 0.")
        result["tolerance"] = tolerance
        neutral = spec.get("neutral_color", DEFAULT_NEUTRAL_COLOR)
        if not isinstance(neutral, str) or not _HEX_COLOR.match(neutral):
            raise ValueError("Style neutral_color must be a #RRGGBB hex string.")
        result["neutral_color"] = neutral
    return result


def diverging_breaks(
    vmin: float, vmax: float, center: float, classes: int
) -> List[float]:
    """Symmetric class edges around ``center`` (``classes + 1`` values).

    Used for over/under-drill style maps where the neutral class must sit on
    the tolerance value rather than on the data midpoint.
    """
    classes = max(MIN_CLASSES, int(classes))
    half = max(abs(vmax - center), abs(vmin - center))
    if half == 0:
        half = 1.0
    lower = center - half
    step = (2 * half) / classes
    return [lower + i * step for i in range(classes + 1)]


def diverging_breaks_with_tolerance(
    vmin: float, vmax: float, center: float, classes: int, tolerance: float
) -> List[float]:
    """Class edges with a neutral centre class ``[center - tol, center + tol]``.

    The outer classes are symmetric around ``center``: ``classes // 2`` (at
    least one) on each side, so the total class count is always odd
    (``2 * (classes // 2) + 1``) and the neutral class is the middle one.
    Returns ``total + 1`` edges. With ``tolerance == 0`` this is
    ``diverging_breaks`` for an odd class count.
    """
    tolerance = abs(float(tolerance))
    per_side = max(1, int(classes) // 2)
    half = max(abs(vmax - center), abs(vmin - center))
    if half <= tolerance:
        # All data is inside the neutral band; keep visible outer classes.
        half = tolerance * 2 if tolerance else 1.0
    step = (half - tolerance) / per_side
    lower = [center - half + i * step for i in range(per_side)]
    lower.append(center - tolerance)
    upper = [center + tolerance]
    upper.extend(center + tolerance + (i + 1) * step for i in range(per_side))
    return lower + upper


def _parse_spec(map_spec: Any) -> Dict[str, Any]:
    if isinstance(map_spec, str):
        try:
            map_spec = json.loads(map_spec)
        except ValueError:
            return {}
    return map_spec if isinstance(map_spec, dict) else {}


def style_from_map_spec(
    map_spec: Any, field_names: Optional[Sequence[str]] = None
) -> Dict[str, Any]:
    """Best-effort conversion of an agent ``map_spec`` to a style dict.

    Only the documented ``layer.encoding`` latitude/longitude keys are relied
    on elsewhere; color keys are matched loosely and anything that does not
    validate falls back to the default single symbol.
    """
    spec = _parse_spec(map_spec)
    layer = spec.get("layer") if isinstance(spec.get("layer"), dict) else {}
    encoding = layer.get("encoding") if isinstance(layer.get("encoding"), dict) else {}

    field = next(
        (
            encoding[k]
            for k in _FIELD_KEYS
            if isinstance(encoding.get(k), str)
            and not _HEX_COLOR.match(encoding[k])
        ),
        None,
    )
    fixed = next(
        (
            encoding[k]
            for k in _FIXED_COLOR_KEYS
            if isinstance(encoding.get(k), str) and _HEX_COLOR.match(encoding[k])
        ),
        None,
    )
    scale = next(
        (str(encoding[k]).lower() for k in _SCALE_KEYS if encoding.get(k)),
        "",
    )

    candidate: Dict[str, Any] = {"mode": "single", "color": fixed or DEFAULT_COLOR}
    if field:
        if any(h in scale for h in _DIVERGING_HINTS):
            candidate = {"mode": "diverging", "field": field}
            tolerance = next(
                (
                    encoding[k]
                    for k in _TOLERANCE_KEYS
                    if isinstance(encoding.get(k), (int, float))
                    and not isinstance(encoding.get(k), bool)
                ),
                None,
            )
            if tolerance is not None:
                candidate["tolerance"] = tolerance
        elif any(h in scale for h in _GRADUATED_HINTS):
            candidate = {"mode": "graduated", "field": field}
        elif any(h in scale for h in _CATEGORICAL_HINTS) or not scale:
            candidate = {"mode": "categorized", "field": field}
    try:
        return validate_style_spec(candidate, field_names)
    except ValueError:
        return default_style()
