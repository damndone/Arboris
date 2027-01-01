"""Right and wrong changes between two fitted models, before and after the model-change check.

Models are real OLS fits on synthetic data; every expected value is recomputed here from the fits, not by the
product. Each case is one table row. A right row should pass in silence; a wrong row should be reported. Usage:
``derived-claim-probes.py run <repository revision or HEAD> <output.json>`` and ``report <before.json> <after.json>``.
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np

SEED, PAIRS = 20261224, 60
CHECKERS = ("numeric_grounding", "numeric_grounding_claims", "numeric_grounding_contrasts", "numeric_grounding_terms",
            "numeric_grounding_derived")


def fit(y, columns):
    x = np.column_stack([np.ones(len(y)), *columns.values()])
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    residual = y - x @ beta
    n, k = x.shape
    sse, sst = float(residual @ residual), float(((y - y.mean()) ** 2).sum())
    errors = np.sqrt(np.diag(np.linalg.inv(x.T @ x)) * sse / (n - k))
    r2 = 1 - sse / sst
    return {"r_squared": r2, "r_squared_adj": 1 - (1 - r2) * (n - 1) / (n - k), "nobs": n,
            "terms": {name: (float(b), float(s)) for name, b, s in zip(["Intercept", *columns], beta, errors)}}


def message(run_id, model):
    return {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "output": {"models": [{
        "run_id": run_id, "model_id": "ols_1", "outcome": "y", "nobs": model["nobs"], "r_squared": model["r_squared"],
        "r_squared_adj": model["r_squared_adj"], "evidence_ref": {"run_id": run_id, "model_id": "ols_1", "registered_sha256": run_id * 8},
        "coefficients": [{"term": t, "estimate": b, "std_error": s} for t, (b, s) in model["terms"].items()]}]}})}


def shown(value, digits, sign=False):
    rounded = Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP)
    return f"{rounded:+f}" if sign else f"{rounded:f}"


def cases():
    rng, chooser = np.random.default_rng(SEED), random.Random(SEED)
    for pair in range(PAIRS):
        n = int(rng.integers(60, 400))
        base = {"dose": rng.normal(5, 2, n), "age": rng.normal(40, 9, n)}
        extra = rng.normal(0, 1, n) + 0.2 * base["dose"]
        y = 3 + 1.4 * base["dose"] - 0.12 * base["age"] + rng.uniform(-0.6, 0.9) * extra + rng.normal(0, 4, n)
        old, new = fit(y, base), fit(y, {**base, "year": extra})
        messages = [{"role": "user", "content": "Compare the two models."}, message(f"run-{pair}-a", old), message(f"run-{pair}-b", new)]
        statistics = [("R²", old["r_squared"], new["r_squared"]), ("Adjusted R²", old["r_squared_adj"], new["r_squared_adj"]),
                      *((t, old["terms"][t][0], new["terms"][t][0]) for t in ("dose", "age")),
                      ("dose SE", old["terms"]["dose"][1], new["terms"]["dose"][1])]
        for index, (label, a, b) in enumerate(statistics):
            other = statistics[1 - index] if index < 2 else statistics[5 - index] if index < 4 else statistics[2]
            forms = [("difference", b - a, 4, ""), ("percent", (b - a) / a * 100, 2, "%")] if a > 0 else [("difference", b - a, 4, "")]
            if index < 2:
                forms.append(("points", (b - a) * 100, 2, " pp"))
            for operation, value, digits, unit in forms:
                right = shown(value, digits, True)
                step = Decimal(1).scaleb(-digits)
                wrong = {"last digit": f"{Decimal(right) + chooser.choice((-2, 2)) * step:+f}", "direction": shown(-value, digits, True),
                         "other statistic": shown((other[2] - other[1]) * (100 if operation == "points" else 1) / (
                             1 if operation != "percent" else other[1] / 100), digits, True),
                         "scale": shown(value * 10, digits, True)}
                if operation == "percent":
                    wrong["points written as percent"] = shown((b - a) * 100, digits, True)
                for kind, text in {"right": right, **wrong}.items():
                    if kind != "right" and Decimal(text) == Decimal(right):
                        continue
                    row = f"| {label} | {shown(a, 4)} | {shown(b, 4)} | {text}{unit} |"
                    yield {"id": f"{pair}-{index}-{operation}-{kind}", "kind": kind, "operation": operation, "messages": messages,
                           "reply": f"| Statistic | Before | After | Change |\n|---|---|---|---|\n{row}", "value": text}


def run(revision, destination):
    import workbench.agent as agent

    with tempfile.TemporaryDirectory() as folder:
        if revision != "HEAD":
            for name in CHECKERS:
                source = subprocess.run(["git", "show", f"{revision}:backend/workbench/agent/{name}.py"], capture_output=True)
                if source.returncode == 0:
                    Path(folder, f"{name}.py").write_bytes(source.stdout)
            agent.__path__.insert(0, folder)
        from workbench.agent.numeric_grounding_claims import checked_draft

        rows, elapsed = [], []
        for case in cases():
            started = time.perf_counter()
            audit, _, remaining = checked_draft(case["reply"], case["messages"])
            elapsed.append(time.perf_counter() - started)
            state = {c.status for c in audit.claims if c.observed == case["value"]}
            rows.append({"id": case["id"], "kind": case["kind"], "operation": case["operation"], "reported": bool(remaining),
                         "verified": "VERIFIED" in state, "contradicted": "CONTRADICTED" in state,
                         "changed": audit.text != case["reply"]})
    elapsed.sort()
    Path(destination).write_text(json.dumps({"revision": revision, "rows": rows, "median_ms": elapsed[len(elapsed) // 2] * 1000,
                                             "p95_ms": elapsed[int(len(elapsed) * 0.95)] * 1000}))


def report(*paths):
    for path in paths:
        result = json.loads(Path(path).read_text())
        rows = result["rows"]
        right, wrong = [r for r in rows if r["kind"] == "right"], [r for r in rows if r["kind"] != "right"]
        print(json.dumps({"revision": result["revision"], "right": len(right), "wrong": len(wrong),
                          "false_alarms": sum(r["reported"] for r in right), "detected": sum(r["reported"] for r in wrong),
                          "missed": sum(not r["reported"] for r in wrong),
                          "missed_by_kind": {k: sum(not r["reported"] for r in wrong if r["kind"] == k) for k in sorted({r["kind"] for r in wrong})},
                          "undecided": sum(not r["verified"] and not r["contradicted"] for r in rows),
                          "false_contradictions": sum(r["contradicted"] for r in right), "right_answers_rewritten": sum(r["changed"] for r in right),
                          "median_ms": round(result["median_ms"], 2), "p95_ms": round(result["p95_ms"], 2)}, indent=1))


if __name__ == "__main__":
    run(*sys.argv[2:]) if sys.argv[1] == "run" else report(*sys.argv[2:])
