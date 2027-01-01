"""Check declared rank tests and optional registered-input summaries against both reference programs."""
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
import sys
from xml.etree import ElementTree

import numpy as np
import pandas as pd

from workbench.research_contracts import input_request
from workbench.services.pack_registry import p7_pack_registry
from workbench.statistical_test_kernels import posthoc_anova


def results(xml):
    if not xml:
        return []
    props = ElementTree.parse(xml).iter("property")
    rows = [json.loads(t.get("value")) for t in props if t.get("name", "").startswith("pair_")]
    assert len(rows) == 10
    return [(r, lp) for r, p, lp in rows if lp is not None]


def prepare(folder, rows):
    root = Path(__file__).resolve().parents[3] / "local"
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("Use the prepared ranks directory inside this checkout's local directory.")
    assert rows
    for filename, encode in (("rho.txt", repr), ("rho-r.txt", float.hex)):
        with (folder/filename).open("x") as dest:
            for rho, _ in rows:
                print(encode(rho), file=dest)


def run(operation, frame, **options):
    operation_id = "nonparametric." + operation
    spec = dict(input_mode="typed", column_bindings=dict(x="x", y="y") if len(frame.columns) == 2 else
                dict(columns=list(frame)), options=dict(fit_policy_version=7, **options))
    op = p7_pack_registry.get(operation_id)
    request = op.preflight(frame, input_request(operation_id, spec))
    payload = op.execute(frame, request)
    op.validate_result(payload)
    return payload["result"]


def check(folder, source, large):
    gaps = defaultdict(list)
    counts = Counter()

    def compare(value, target, bound):
        error = abs(value-target)
        assert error <= bound, (source, key, error, bound)
        gaps[key].append(error)

    def logged(row, target):
        value = row.get("log_p_value")
        compare(value if value is not None else math.log(row["p_value"]), target, 1e-10)
        if math.exp(target) == 0:
            assert row["p_value"] is None and row["p_value_display"] == "< 5e-324"

    for line in (folder/f"{source}.txt").read_text().splitlines():
        key, *tokens = line.split()
        counts[key] += 1
        numbers = list(map(float, tokens))
        n = int(numbers[0])
        if key == "block":
            _, design, statistic, df, log_p = numbers
            x = np.arange(n)
            frame = pd.DataFrame({str(j): (x+j, 3*x+(x+j)%3, (x+j)//2)[int(design)] for j in range(3)})
            row = run("friedman", frame)
            assert row["inference"]["degrees_of_freedom"] == df
            assert row["shape"] == dict(blocks=n, conditions=3)
            compare(row["statistic"], statistic, 1e-13)
            logged(row, log_p)
        elif key in {"signed", "group", "zeros", "allocation"}:
            options = {}
            if key == "zeros":
                x = np.arange(3000.)
                y = np.zeros_like(x)
                options["zero_method"] = ("wilcox", "pratt", "zsplit")[n]
            else:
                x = np.arange(1., n+1)
                if key == "allocation":
                    y = x+n if n == 520 else x*2
                    options.update(method="exact", alternative="less")
                else:
                    y = x-n if key == "group" else np.zeros_like(x)
                    options["alternative"] = "greater"
            independent = key == "group" or (key == "allocation" and n == 520)
            method = "mann_whitney" if independent else "wilcoxon_signed_rank"
            logged(run(method, pd.DataFrame(dict(x=x, y=y)), **options), numbers[-1])
        elif key == "tie":
            x = np.repeat(np.arange(1700), 2)
            frame = pd.DataFrame(dict(x=x, y=-(x//2)))
            for variant in ("b", "c"):
                row = run("kendall", frame, variant=variant)
                if variant == "b":
                    compare(row["statistic"], numbers[0], 1e-14)
                logged(row, numbers[-1])
        elif key == "residual":
            assert abs(numbers[0]-45) <= 1e-13
            groups = {str(i): np.tile(np.arange(4.), 3)+i for i in range(3)}
            row = posthoc_anova(groups, correction="bonferroni")
            compare(row["statistic"], numbers[1], 1e-13)
            compare(row["p_value"], numbers[2], 1e-16)
        elif key == "point":
            data = pd.DataFrame(dict(x=np.ones(8), y=np.ones(8)))
            row = run("mann_whitney", data, method="permutation", n_resamples=199, seed=17)
            assert (row["statistic"], row["p_value"]) == tuple(numbers)
            try:
                run("mann_whitney", data)
            except ValueError as error:
                assert "tied" in str(error)
            else:
                raise AssertionError("The asymptotic variance must not be zero.")
        elif key == "large":
            r, lp = large[counts[key]-1]
            assert r == numbers[0]
            compare(lp, numbers[1], 1e-10)
        else:
            raise ValueError(key)
    assert counts == Counter(block=9, signed=2, group=2, zeros=3, allocation=2, tie=1, residual=1, point=1, large=len(large))
    print(source, sum(counts.values()), "rows", {k: max(v) for k, v in gaps.items()})


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled.")
    action, folder, *extra = sys.argv[1:]
    data = results(extra[0] if extra else None)
    if action == "inputs":
        prepare(Path(folder), data)
    elif action == "verify":
        for implementation in ("r", "stata"):
            check(Path(folder), implementation, data)
    else:
        raise SystemExit("Use inputs RANKS_DIR TEST_XML or verify RANKS_DIR [TEST_XML].")
