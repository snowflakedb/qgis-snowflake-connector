"""H3-aware export helpers (pure Python, no QGIS imports).

When the source layer is an H3 layer (``geo_column_type`` NUMBER or TEXT) the
export writes the H3 cell index instead of the cell polygon, into a column of
the same type.
"""

import typing

from .sql import quote_literal

H3_COLUMN_TYPES = ("NUMBER", "TEXT")


def is_h3_column_type(column_type: typing.Optional[str]) -> bool:
    return (column_type or "").upper() in H3_COLUMN_TYPES


def h3_cell_text(value) -> typing.Optional[str]:
    """Cell index as the text stored in the CSV (``None`` = NULL).

    Whole-number floats are written without exponent so ``TO_NUMBER`` can
    parse them.
    """
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def h3_copy_expression(column_type: str, position: int = 1) -> str:
    """COPY select expression for the H3 column (``$<position>`` is the CSV text)."""
    if column_type.upper() == "NUMBER":
        return f"TO_NUMBER(${position})"
    return f"${position}"


def h3_values_literal(column_type: str, value) -> str:
    """SQL literal for the H3 column in the ``INSERT ... VALUES`` fallback."""
    text = h3_cell_text(value)
    if text is None:
        return "NULL"
    if column_type.upper() == "NUMBER":
        try:
            return str(int(text))
        except ValueError:
            return "NULL"
    return quote_literal(text)
