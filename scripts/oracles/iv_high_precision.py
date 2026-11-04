#!/usr/bin/env python3
"""IV 2SLS estimates and specification statistics in 60-digit decimal arithmetic.

Floats convert to Decimal exactly, so this is the exact answer for the given doubles to far more
digits than either engine keeps. Used to judge which engine is closer when they disagree:

    PYTHONPATH=backend .venv/bin/python scripts/oracles/iv_high_precision.py
"""
from __future__ import annotations

from decimal import Decimal, getcontext
import json
import sys
from pathlib import Path
import warnings

getcontext().prec = 60
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))


def column(values):
    return [Decimal(float(value)) for value in values]


def dot(a, b):
    return sum((x * y for x, y in zip(a, b)), Decimal(0))


def solve(matrix, rhs):
    size = len(rhs)
    a = [row[:] + [rhs[index]] for index, row in enumerate(matrix)]
    for pivot in range(size):
        best = max(range(pivot, size), key=lambda row: abs(a[row][pivot]))
        a[pivot], a[best] = a[best], a[pivot]
        for row in range(pivot + 1, size):
            factor = a[row][pivot] / a[pivot][pivot]
            a[row] = [x - factor * y for x, y in zip(a[row], a[pivot])]
    out = [Decimal(0)] * size
    for row in reversed(range(size)):
        out[row] = (a[row][size] - sum(a[row][j] * out[j] for j in range(row + 1, size))) / a[row][row]
    return out


def coefficients(columns, target):
    gram = [[dot(a, b) for b in columns] for a in columns]
    return solve(gram, [dot(a, target) for a in columns])


def fitted(columns, target):
    beta = coefficients(columns, target)
    return [sum(b * c[i] for b, c in zip(beta, columns)) for i in range(len(target))]


def exact(data, endog, instruments):
    n = len(data)
    one = [Decimal(1)] * n
    w, y = column(data["w"]), column(data["y"])
    x2 = [column(data[name]) for name in endog]
    excluded = [column(data[name]) for name in instruments]
    z = [one, w, *excluded]
    x = [one, w, *x2]
    x_hat = [fitted(z, c) for c in x]
    beta = coefficients(x_hat, y)
    e = [y[i] - sum(b * c[i] for b, c in zip(beta, x)) for i in range(n)]
    out = {f"params.{name}": float(value) for name, value in zip(["Intercept", "w", *endog], beta)}
    q = len(instruments) - len(endog)
    if q:
        endog_hat = [fitted(z, c) for c in x2]
        basis = [one, w, *endog_hat]
        scores = []
        for instrument in excluded[:q]:
            projected = fitted(basis, instrument)
            scores.append([(instrument[i] - projected[i]) * e[i] for i in range(n)])
        explained = fitted(scores, one)
        out["wooldridge_overid"] = float(dot(explained, explained))
        p_z_e = fitted(z, e)
        out["sargan"] = float(Decimal(n) * dot(p_z_e, p_z_e) / dot(e, e))
    return out


def main():
    import test_fast_engine_iv as cases

    report = []
    for rows, case, shape in ((20_000, "two_endogenous", "plain"), (20_000, "two_endogenous", "heavy_tails"),
                              (400, "two_endogenous", "scaled"), (400, "over", "scaled")):
        data = cases._design(rows, rows + len(case), scale=1e6 if shape == "scaled" else 1.0,
                             heavy_tails=shape == "heavy_tails")
        endog, instruments = cases.DESIGNS[case]
        truth = exact(data, endog, instruments)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fast = cases.comparable_numbers(cases._fast(data, endog, instruments, "unadjusted"))
            reference = cases.comparable_numbers(cases._reference(data, endog, instruments, "unadjusted"))
        for name, value in truth.items():
            report.append({"rows": rows, "case": case, "shape": shape, "number": name, "exact": value,
                           "fast_relative_error": abs(fast[name] - value) / abs(value),
                           "reference_relative_error": abs(reference[name] - value) / abs(value)})
    for row in report:
        print(json.dumps(row))


if __name__ == "__main__":
    main()
