"""Safe QGIS-expression -> Snowflake SQL compilation.

QGIS feature requests (filter expressions) and layer subset strings can carry
attacker-influenceable predicates that QGIS persists verbatim inside .qgs/.qgz
project files. Concatenating that text straight into SQL is a SQL-injection sink
(SNOW-3712078 / SNOW-3712093).

Instead of trusting the text, we parse it with ``QgsExpression`` and walk the
resulting AST ourselves, emitting Snowflake SQL only for a small whitelist of
node types and operators and routing every identifier and literal through our
quoting helpers. Anything outside that whitelist makes the whole compilation
fail (returns ``None``), so raw predicate text is never pushed down to
Snowflake; the caller falls back to client-side filtering (or rejects the
subset string).

Note: QGIS' own C++ SQL expression compiler is deliberately *not* exposed in
the Python bindings, so we cannot subclass it; the ``QgsExpression`` AST node
API used here is the supported PyQGIS surface.
"""

import datetime
from typing import Optional

import qgis.core as _qgis_core
from qgis.core import (
    QgsExpression,
    QgsExpressionNodeBinaryOperator,
    QgsExpressionNodeColumnRef,
    QgsExpressionNodeInOperator,
    QgsExpressionNodeLiteral,
    QgsExpressionNodeUnaryOperator,
    QgsFields,
)

from .sql import quote_identifier, quote_literal

# Resolved defensively: older QGIS builds may not expose these node classes.
_NodeFunction = getattr(_qgis_core, "QgsExpressionNodeFunction", None)
_NodeBetween = getattr(_qgis_core, "QgsExpressionNodeBetweenOperator", None)


def _resolve_enum(owner, nested_name: str, member: str):
    """Resolve an enum member that may be exposed unscoped on ``owner`` or
    scoped under ``owner.<nested_name>`` depending on the PyQGIS build."""
    if hasattr(owner, member):
        return getattr(owner, member)
    nested = getattr(owner, nested_name, None)
    if nested is not None and hasattr(nested, member):
        return getattr(nested, member)
    return None


# Map the safe subset of QGIS binary operators to their Snowflake SQL spelling.
# Arithmetic / concat / regexp / power / integer-div are intentionally omitted
# so only boolean predicates ever compile.
_BINARY_SQL = {}
for _member, _sql in (
    ("boEQ", "="),
    ("boNE", "<>"),
    ("boLE", "<="),
    ("boGE", ">="),
    ("boLT", "<"),
    ("boGT", ">"),
    ("boAnd", "AND"),
    ("boOr", "OR"),
    ("boLike", "LIKE"),
    ("boILike", "ILIKE"),
    ("boNotLike", "NOT LIKE"),
    ("boNotILike", "NOT ILIKE"),
    ("boIs", "IS"),
    ("boIsNot", "IS NOT"),
):
    _key = _resolve_enum(QgsExpressionNodeBinaryOperator, "BinaryOperator", _member)
    if _key is not None:
        _BINARY_SQL[_key] = _sql

_UO_NOT = _resolve_enum(QgsExpressionNodeUnaryOperator, "UnaryOperator", "uoNot")


def _compile_column(node, fields: QgsFields) -> Optional[str]:
    if fields is None:
        return None
    idx = fields.lookupField(node.name())
    if idx < 0:
        return None
    # Emit the canonical field name from the layer, not the raw reference.
    return quote_identifier(fields.at(idx).name())


def _compile_literal(node) -> Optional[str]:
    value = node.value()
    if value is None:
        return "NULL"
    # bool must be checked before int (bool is a subclass of int).
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value)
    if isinstance(value, str):
        return quote_literal(value)
    return None


def _compile_unary(node, fields: QgsFields) -> Optional[str]:
    if _UO_NOT is None or node.op() != _UO_NOT:
        return None
    operand = _compile_node(node.operand(), fields)
    if operand is None:
        return None
    return f"(NOT {operand})"


def _compile_binary(node, fields: QgsFields) -> Optional[str]:
    sql_op = _BINARY_SQL.get(node.op())
    if sql_op is None:
        return None
    left = _compile_node(node.opLeft(), fields)
    right = _compile_node(node.opRight(), fields)
    if left is None or right is None:
        return None
    return f"({left} {sql_op} {right})"


def _compile_in(node, fields: QgsFields) -> Optional[str]:
    left = _compile_node(node.node(), fields)
    if left is None:
        return None
    node_list = node.list()
    if node_list is None:
        return None
    members = node_list.list()
    if not members:
        return None
    compiled_members = []
    for member in members:
        compiled = _compile_node(member, fields)
        if compiled is None:
            return None
        compiled_members.append(compiled)
    keyword = "NOT IN" if node.isNotIn() else "IN"
    return f"({left} {keyword} ({', '.join(compiled_members)}))"


def _numeric_literal(node):
    """Return the int/float value of a numeric literal node, else ``None``."""
    if not isinstance(node, QgsExpressionNodeLiteral):
        return None
    value = node.value()
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _integer_literal(node) -> Optional[int]:
    value = _numeric_literal(node)
    if value is None or value != int(value):
        return None
    return int(value)


def _string_literal(node) -> Optional[str]:
    if not isinstance(node, QgsExpressionNodeLiteral):
        return None
    value = node.value()
    return value if isinstance(value, str) else None


def _single_string_arg(args) -> Optional[str]:
    """First arg as a string literal; QGIS pads the optional format/locale
    parameters with NULL literals, which are accepted, anything else is not."""
    if not args or any(
        not isinstance(a, QgsExpressionNodeLiteral) or a.value() is not None
        for a in args[1:]
    ):
        return None
    return _string_literal(args[0])


def _compile_make_datetime(args) -> Optional[str]:
    if len(args) != 6:
        return None
    parts = [_integer_literal(a) for a in args[:5]]
    seconds = _numeric_literal(args[5])
    if seconds is None or any(p is None for p in parts):
        return None
    whole, nanos = divmod(int(round(seconds * 1_000_000_000)), 1_000_000_000)
    year, month, day, hour, minute = parts
    return (
        f"TIMESTAMP_NTZ_FROM_PARTS({year}, {month}, {day}, {hour}, {minute}, "
        f"{whole}, {nanos})"
    )


def _compile_make_date(args) -> Optional[str]:
    if len(args) != 3:
        return None
    parts = [_integer_literal(a) for a in args]
    if any(p is None for p in parts):
        return None
    return f"DATE_FROM_PARTS({parts[0]}, {parts[1]}, {parts[2]})"


def _compile_to_datetime(args) -> Optional[str]:
    text = _single_string_arg(args)
    if text is None:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return None
    return f"{quote_literal(parsed.isoformat(sep=' '))}::TIMESTAMP_NTZ"


def _compile_to_date(args) -> Optional[str]:
    text = _single_string_arg(args)
    if text is None:
        return None
    try:
        parsed = datetime.date.fromisoformat(text.strip())
    except ValueError:
        return None
    return f"{quote_literal(parsed.isoformat())}::DATE"


# Only temporal constructors with literal arguments compile; keyed by the QGIS
# function name and matched against the node's function index.
_FUNCTION_COMPILERS = {
    "make_datetime": _compile_make_datetime,
    "make_date": _compile_make_date,
    "to_datetime": _compile_to_datetime,
    "to_date": _compile_to_date,
}


def _compile_function(node) -> Optional[str]:
    fn_index = node.fnIndex()
    for name, compiler in _FUNCTION_COMPILERS.items():
        if fn_index == QgsExpression.functionIndex(name):
            args_node = node.args()
            args = args_node.list() if args_node is not None else []
            return compiler(args)
    return None


def _compile_between(node, fields: QgsFields) -> Optional[str]:
    value = _compile_node(node.node(), fields)
    low = _compile_node(node.lowerBound(), fields)
    high = _compile_node(node.higherBound(), fields)
    if value is None or low is None or high is None:
        return None
    keyword = "NOT BETWEEN" if node.negate() else "BETWEEN"
    return f"({value} {keyword} {low} AND {high})"


def _compile_node(node, fields: QgsFields) -> Optional[str]:
    if node is None:
        return None
    if isinstance(node, QgsExpressionNodeColumnRef):
        return _compile_column(node, fields)
    if isinstance(node, QgsExpressionNodeLiteral):
        return _compile_literal(node)
    if isinstance(node, QgsExpressionNodeUnaryOperator):
        return _compile_unary(node, fields)
    if isinstance(node, QgsExpressionNodeBinaryOperator):
        return _compile_binary(node, fields)
    if isinstance(node, QgsExpressionNodeInOperator):
        return _compile_in(node, fields)
    if _NodeFunction is not None and isinstance(node, _NodeFunction):
        return _compile_function(node)
    if _NodeBetween is not None and isinstance(node, _NodeBetween):
        return _compile_between(node, fields)
    # Other functions, CASE/condition, index operators, etc. are refused.
    return None


def compile_expression_to_sql(
    expression_text: str, fields: QgsFields
) -> Optional[str]:
    """Return safe Snowflake SQL for ``expression_text``, or ``None`` if it
    cannot be fully and safely compiled.

    ``None`` means the caller MUST NOT push the predicate down (filter
    client-side or reject it); it must never fall back to using the raw text.
    """
    if not expression_text or fields is None:
        return None
    try:
        expression = QgsExpression(expression_text)
        if expression.hasParserError():
            return None
        root = expression.rootNode()
        if root is None:
            return None
        return _compile_node(root, fields) or None
    except Exception:
        return None
