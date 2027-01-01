"""Translate validated contrast specifications before converting their weights to double."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from fractions import Fraction

from ..data_v2 import numeric_literal


@dataclass(frozen=True)
class ContrastCoordinates:
    intercept: str
    shifts: dict
    level: int | float
    units: dict = field(default_factory=dict)

    def linear(self, terms, constant=0):
        def finite(value):
            result = float(value)
            if not result and value:
                raise ValueError("The contrast weight underflows. Rescale the expression.")
            return result

        if any(type(v) not in (Fraction, int, float) for v in (constant, *terms.values())):
            raise ValueError("Only numeric coefficients and constants can be combined.")
        weights = {name: Fraction(value) for name, value in terms.items()}
        for value in weights.values():
            finite(value)
        multiplier = weights.get(self.intercept, 0)
        if multiplier:
            for name, offset in self.shifts.items():
                weights[name] = weights.get(name, 0) - multiplier * Fraction(offset)
        return ({name: finite(value / Fraction(self.units.get(name, 1))) for name, value in weights.items()},
                finite(Fraction(constant) + multiplier * Fraction(self.level)))

    def expression(self, node, text):
        """Collect affine subexpressions, including those inside a nonlinear function."""
        def render(value):
            if isinstance(value, str):
                return value
            weights, constant = self.linear(*value)
            summands = [f"({n!r} * b[{name!r}])" for name, n in weights.items() if n]
            if constant or not summands:
                summands.append(repr(constant))
            return "(" + " + ".join(summands) + ")"

        def scale(value, factor):
            terms, constant = value
            return {name: weight * factor for name, weight in terms.items()}, constant * factor

        def visit(part):
            if isinstance(part, ast.Constant):
                value = numeric_literal(ast.get_source_segment(text, part)) if type(part.value) is float else part.value
                return {}, Fraction(value)
            if isinstance(part, (ast.Name, ast.Subscript)):
                name = part.id if isinstance(part, ast.Name) else part.slice.value
                return {name: Fraction(1)}, Fraction(0)
            if isinstance(part, ast.Call):
                return f"{part.func.id}({render(visit(part.args[0]))})"
            if isinstance(part, ast.UnaryOp):
                child = visit(part.operand)
                if isinstance(part.op, ast.UAdd):
                    return child
                return f"(-{child})" if isinstance(child, str) else scale(child, -1)
            left, right = visit(part.left), visit(part.right)
            if not isinstance(left, str) and not isinstance(right, str):
                if isinstance(part.op, (ast.Add, ast.Sub)):
                    if isinstance(part.op, ast.Sub):
                        right = scale(right, -1)
                    terms = left[0].copy()
                    for name, weight in right[0].items():
                        terms[name] = terms.get(name, 0) + weight
                    return terms, left[1] + right[1]
                if isinstance(part.op, ast.Mult):
                    if not left[0]:
                        return scale(right,left[1])
                    if not right[0]:
                        return scale(left,right[1])
                if isinstance(part.op, ast.Div) and not right[0] and right[1]:
                    return scale(left, 1 / right[1])
            symbol = {ast.Add:"+", ast.Sub:"-", ast.Mult:"*", ast.Div:"/", ast.Pow:"**"}[type(part.op)]
            return f"({render(left)} {symbol} {render(right)})"

        result = visit(node)
        return result if isinstance(result, str) else self.linear(*result)
