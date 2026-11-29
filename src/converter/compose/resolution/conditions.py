"""Safe evaluation of manifest-recorded Ren'Py condition expressions."""

from __future__ import annotations

import ast
from collections.abc import Collection, Mapping
from typing import cast

from ...utility.immutability import JsonValue
from ..runtime_manifest.schema import ConditionDefinition

_FORBIDDEN_NODES: tuple[type[ast.AST], ...] = (
    ast.Call,
    ast.Await,
    ast.Yield,
    ast.YieldFrom,
    ast.Lambda,
    ast.Attribute,
    ast.Subscript,
    ast.Slice,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.NamedExpr,
    ast.Starred,
    ast.FormattedValue,
    ast.JoinedStr,
)

_ALLOWED_COMPARE_OPS: tuple[type[ast.cmpop], ...] = (
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.Is,
    ast.IsNot,
    ast.In,
    ast.NotIn,
)


class _UnsupportedExpression(Exception):
    """Internal signal for an expression outside the safe literal subset."""


def _scalar(value: object) -> JsonValue:
    if value is None or isinstance(value, (str, bool, int, float)):
        return cast(JsonValue, value)
    raise _UnsupportedExpression("condition operand is not a JSON scalar")


def _literal(node: ast.expr) -> JsonValue:
    if isinstance(node, ast.Constant):
        return _scalar(node.value)
    if isinstance(node, (ast.List, ast.Tuple)):
        return tuple(_literal(item) for item in node.elts)
    raise _UnsupportedExpression("only literal operands are supported")


def _name_value(
    node: ast.Name,
    attributes: Collection[str],
    store: Mapping[str, JsonValue],
) -> JsonValue:
    if node.id in store:
        return store[node.id]
    if node.id in attributes:
        return True
    raise _UnsupportedExpression("unknown condition name")


def _compare(left: JsonValue, operator: ast.cmpop, right: JsonValue) -> bool:
    if isinstance(operator, ast.Eq):
        return left == right
    if isinstance(operator, ast.NotEq):
        return left != right
    if isinstance(operator, ast.Is):
        return left is right
    if isinstance(operator, ast.IsNot):
        return left is not right
    if isinstance(operator, ast.In):
        if isinstance(right, tuple):
            return left in right
        raise _UnsupportedExpression("membership requires a literal sequence")
    if isinstance(operator, ast.NotIn):
        if isinstance(right, tuple):
            return left not in right
        raise _UnsupportedExpression("membership requires a literal sequence")

    if isinstance(left, bool) or isinstance(right, bool):
        raise _UnsupportedExpression("ordered comparison requires numbers or strings")
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        left_number = float(left)
        right_number = float(right)
        if isinstance(operator, ast.Lt):
            return left_number < right_number
        if isinstance(operator, ast.LtE):
            return left_number <= right_number
        if isinstance(operator, ast.Gt):
            return left_number > right_number
        if isinstance(operator, ast.GtE):
            return left_number >= right_number
        raise _UnsupportedExpression("unsupported comparison operator")

    if isinstance(left, str) and isinstance(right, str):
        if isinstance(operator, ast.Lt):
            return left < right
        if isinstance(operator, ast.LtE):
            return left <= right
        if isinstance(operator, ast.Gt):
            return left > right
        if isinstance(operator, ast.GtE):
            return left >= right
        raise _UnsupportedExpression("unsupported comparison operator")

    raise _UnsupportedExpression("incompatible comparison operands")


def _eval_node(
    node: ast.expr,
    attributes: Collection[str],
    store: Mapping[str, JsonValue],
) -> bool:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return node.value
        raise _UnsupportedExpression("condition value is not a boolean literal")

    if isinstance(node, ast.Name):
        value = _name_value(node, attributes, store)
        if isinstance(value, bool):
            return value
        raise _UnsupportedExpression("store condition value is not boolean")

    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _eval_node(node.operand, attributes, store)

    if isinstance(node, ast.BoolOp):
        values = [_eval_node(value, attributes, store) for value in node.values]
        if isinstance(node.op, ast.And):
            return all(values)
        if isinstance(node.op, ast.Or):
            return any(values)
        raise _UnsupportedExpression("unsupported boolean operator")

    if isinstance(node, ast.Compare):
        if len(node.ops) != 1 or len(node.comparators) != 1:
            raise _UnsupportedExpression("chained comparisons are unsupported")
        operator = node.ops[0]
        if not isinstance(operator, _ALLOWED_COMPARE_OPS):
            raise _UnsupportedExpression("unsupported comparison operator")
        right_node = node.comparators[0]
        left_value = (
            _name_value(node.left, attributes, store)
            if isinstance(node.left, ast.Name)
            else _literal(node.left)
        )
        right_value = (
            _name_value(right_node, attributes, store)
            if isinstance(right_node, ast.Name)
            else _literal(right_node)
        )
        return _compare(left_value, operator, right_value)

    raise _UnsupportedExpression("unsupported condition syntax")


def _evaluate_text(
    text: str,
    attributes: Collection[str],
    store: Mapping[str, JsonValue],
) -> bool | None:
    if "[" in text or "]" in text or "{" in text or "}" in text:
        return None
    try:
        tree = ast.parse(text, mode="eval")
        if any(isinstance(node, _FORBIDDEN_NODES) for node in ast.walk(tree)):
            return None
        return _eval_node(tree.body, attributes, store)
    except (SyntaxError, _UnsupportedExpression, KeyError, TypeError, ValueError):
        return None


def evaluate_condition(
    condition: ConditionDefinition,
    attributes: Collection[str],
    store: Mapping[str, JsonValue],
) -> bool | None:
    """Return the safe boolean value of one manifest condition.

    ``None`` means the expression is outside the supported literal subset and
    the caller must fail closed.  ``if_all``, ``if_any`` and ``if_not`` are
    evaluated as exact attribute gates in addition to the expression text.
    """

    if condition.condition is not None:
        result = _evaluate_text(condition.condition, attributes, store)
        if result is None:
            return None
        if not result:
            return False

    if condition.if_all and not all(item in attributes for item in condition.if_all):
        return False
    if condition.if_any and not any(item in attributes for item in condition.if_any):
        return False
    return not (
        condition.if_not and any(item in attributes for item in condition.if_not)
    )


__all__ = ["evaluate_condition"]
