"""Closed comparison grammar shared by the estimator and script exporters."""
from __future__ import annotations

import ast
import math
import operator
from functools import reduce

from ..contracts.model.result_versions import fit_policy
from ..data_v2 import check_order, comparison_values, is_wide, numeric_literal

_OPERATORS = {
    ast.Eq: ("==", operator.eq), ast.NotEq: ("!=", operator.ne),
    ast.Lt: ("<", operator.lt), ast.LtE: ("<=", operator.le),
    ast.Gt: (">", operator.gt), ast.GtE: (">=", operator.ge),
}
_ERROR = ("survey_subpop requires comparisons of columns to literal values, "
          "combined with and, or, or not. For example, use eligible == 1.")


def _number(text, token, name):
    negative = isinstance(token, ast.UnaryOp) and isinstance(token.op, ast.USub)
    node = token.operand if isinstance(token, ast.UnaryOp) else token
    try:
        number = numeric_literal(ast.get_source_segment(text, node))
        return -number if negative else number
    except ValueError as error:
        raise ValueError(f"survey_subpop cannot represent the exact boundary for {name!r}. "
                         "Use an integer, a text identifier or rescale the measurement.") from error


def domain_expression(text, compare, combine, negate):
    if not isinstance(text, str) or len(text) > 500:
        raise ValueError(_ERROR)
    try:
        text = text.strip()
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError(_ERROR) from exc

    def walk(node):
        if isinstance(node, ast.BoolOp):
            return combine(isinstance(node.op, ast.And), [walk(v) for v in node.values])
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.BitOr)):
            return combine(isinstance(node.op, ast.BitAnd), [walk(node.left), walk(node.right)])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.Invert)):
            return negate(walk(node.operand))
        if (not isinstance(node, ast.Compare) or len(node.ops) != 1 or not isinstance(node.left, ast.Name)
                or type(node.ops[0]) not in _OPERATORS):
            raise ValueError(_ERROR)
        try:
            value = ast.literal_eval(node.comparators[0])
        except (TypeError, ValueError) as exc:
            raise ValueError(_ERROR) from exc
        if fit_policy() >= 7 and type(value) is int and value.bit_length() > 1023:
            raise ValueError(f"survey_subpop boundary for {node.left.id} exceeds the numeric range. Use text.")
        if fit_policy() >= 7 and type(value) is float:
            value = _number(text, node.comparators[0], node.left.id)
        if type(value) not in (str, bool, int, float) or isinstance(value, float) and not math.isfinite(value):
            raise ValueError(_ERROR)
        return compare(node.left.id, *_OPERATORS[type(node.ops[0])], value)

    return walk(tree.body)


def _require_comparable(series, value, symbol):
    name = series.name
    if series.hasnans:
        raise ValueError(f"survey_subpop column {name!r} has {int(series.isna().sum())} missing values. "
                         "Define their domain membership explicitly with a recode before fitting.")
    series, kind = comparison_values(series)
    if kind in {"string", "unicode"}:
        valid = isinstance(value, str)
    elif kind == "boolean":
        valid = type(value) is bool or type(value) is int and value in (0, 1)
    elif kind in {"integer", "floating", "mixed-integer-float"}:
        valid = type(value) in (int, float) and not (kind != "integer" and is_wide(value))
    else:
        valid = False
    if not valid:
        raise ValueError(f"survey_subpop cannot compare {name!r} ({kind}) with this literal. "
                         "Use quotes for text, unquoted numbers for numeric columns and exact integers for IDs.")
    if symbol not in ("==", "!="):
        check_order(series, [value])


def domain_mask(text, frame):
    def compare(name, symbol, function, value):
        if name not in frame:
            raise ValueError(f"survey_subpop names missing column {name!r}. Choose a column in the design.")
        if fit_policy() >= 7:
            _require_comparable(frame[name], value, symbol)
        try:
            return function(frame[name], value).to_numpy(dtype=bool, na_value=symbol == "!=")
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"survey_subpop cannot compare {name!r}. Choose a value of the column's type.") from exc

    def combine(every, values):
        return reduce(operator.and_ if every else operator.or_, values)

    return domain_expression(text, compare, combine, operator.invert)
