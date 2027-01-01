"""Reproduce offline comparisons for approved mean contrasts and IV diagnostics."""
import math
from pathlib import Path
import statistics
import sys

import numpy as np
import pandas as pd

from workbench.checks.iv_checks import _ar_region_owned
from workbench.contracts.model.presentation import checked_probability
from workbench.econometrics.panel_iv import run_iv_2sls
from workbench.services.workflow_capability_adapters import _execute_statistical


def mean_samples():
    from tests.test_read_only_analysis import _frame
    from tests.test_research_intents import data

    wages = _frame()
    yield wages.wage.to_numpy(), (wages.group == "b").to_numpy(int)
    for n, first in ((10, "A"), (10, "B"), (20, "B")):
        cities = data(n)
        yield cities.deposits.to_numpy(), (cities.city == first).to_numpy(int)
    for gap in (1., 500.):
        group = np.repeat([0, 1], 240)
        yield np.tile([-1., 0., 1.], 160) + gap * group, group
    yield np.repeat(np.tile([-1., 0., 1.], 10), 2) + np.tile([0., 1e8], 30), np.tile([0, 1], 30)
    yield np.repeat([5., 8.], 4), np.repeat([0, 1], 4)


def results(folder):
    for language in ("r", "stata"):
        rows = [r.split() for r in (folder / (language + ".txt")).read_text().splitlines()]
        assert [int(row[0]) for row in rows] == list(range(1, len(rows) + 1))
        yield language, rows


def mean_checks(folder, prepare):
    samples = [pd.DataFrame(dict(caseid=i, amount=x, site=g)) for i, (x, g) in enumerate(mean_samples(), 1)]
    table = pd.concat(samples, ignore_index=True).to_csv(index=False, float_format="%.17g").encode()
    source = folder / "inputs.csv"
    if prepare:
        with source.open("xb") as target:
            target.write(table)
        return
    assert source.read_bytes() == table
    request = dict(operation_id="test.t_tests", input_mode="frame", column_bindings={"columns": ["amount", "site"]},
                   options=dict(group_column="site", fit_policy_version=7))
    tests = [_execute_statistical(frame, request).payload["result"] for frame in samples]
    for language, rows in results(folder):
        for frame, result, row in zip(samples, tests, rows, strict=True):
            value, = result["results"]
            assert result["fit_policy_version"] == 7 and value["test_type"] == "welch_t_test"
            groups = [frame.amount[frame.site == i] for i in (0, 1)]
            assert value["groups"] == ["0", "1"] and value["group_sizes"] == list(map(len, groups))
            for key, number in zip(("mean_0", "mean_1", "difference"), row[1:4], strict=True):
                assert abs(value["effect"][key] - float(number)) < 1e-14
            if row[4:] == ["unavailable"]:
                assert value["warnings"] == ["T_TEST_ZERO_VARIANCE"]
                assert value["p_value"] is value["statistic"] is None
                continue
            t, df, p, logp = map(float, row[4:])
            assert not value["warnings"] and abs(value["statistic"] - t) < 1e-14 * max(1., abs(t))
            a, b = (statistics.variance(s) / len(s) for s in groups)
            assert abs((a + b)**2 / (a*a/(len(groups[0])-1) + b*b/(len(groups[1])-1)) - df) < 1e-12
            if p:
                assert abs(value["p_value"] / p - 1) < 1e-13
                assert value["p_value"] == value["p_value_corrected"]
                assert max(abs(math.log(x) - logp) for x in (p, value["p_value"])) < 1e-12
            else:
                assert value["p_value"] is value["p_value_corrected"] is None
                assert logp < math.log(math.ulp(0.)) - math.log(2.)
                assert checked_probability(value) == checked_probability(value, "p_value_corrected") == "< 5e-324"
                assert value["log_p_value"] == value["log_p_value_corrected"]
                assert abs(value["log_p_value"] - logp) < 1e-12
        print(language, len(rows), "mean contrasts checked")


def diagnostic_samples():
    for weak in (False, True):
        for q in range(1, 5):
            data = np.random.default_rng(10027 + q).integers(-32, 33, (136 + 8*q, 7)) / 8
            w, v, e = data[:, 0], data[:, 1], data[:, 2]
            x = .5*w + v + (1/64 if weak else .5)*data[:, 3]
            y = 2 - 1.25*x + .5*w + v*.5 + e*(1 + abs(w)/4)
            yield q, pd.DataFrame(dict(y=y, x=x, w=w, **{f"z{k+1}": data[:, k+3] for k in range(4)}))


def probe_values(parts):
    for b in (-2., -1.25, -.75, 0., 2., 30., -30.):
        yield b, False
    for part in parts:
        for end in ("lower", "upper"):
            b = part[end]
            if b is not None:
                yield b, True
                for shift in (-1e-5, 1e-5):
                    yield b + shift * max(1, abs(b)), False


def diagnostic_checks(folder, prepare):
    probes, expected = [], []
    for number, (q, frame) in enumerate(diagnostic_samples(), 1):
        path = folder / f"data{number}.csv"
        if prepare:
            frame.to_csv(path, index=False, mode="x")
        np.testing.assert_array_equal(pd.read_csv(path, float_precision="round_trip").values, frame.values)
        for robust, covariance in enumerate(("unadjusted", "robust")):
            _, fit = run_iv_2sls(frame, "y", ["w"], ["x"], [f"z{k+1}" for k in range(q)], "iv_2sls_1", covariance)
            region = _ar_region_owned(fit)
            assert region["global_certification"]["status"] == "certified"
            parts = region["components"]
            for b, boundary in probe_values(parts):
                probes.append(dict(probe=len(probes)+1, dataset=number, q=q, robust=robust, b=b))
                accepted = any((part["lower"] is None or part["lower"] <= b) and
                               (part["upper"] is None or part["upper"] >= b) for part in parts)
                expected.append((boundary, accepted, region["critical_value"]))
    assert len(probes) == 160 and sum(e[0] for e in expected) == 16
    path = folder / "probes.csv"
    if prepare:
        pd.DataFrame(probes).to_csv(path, index=False, mode="x")
        return
    assert pd.DataFrame(probes).to_csv(index=False).encode() == path.read_bytes()
    previous = []
    for language, rows in results(folder):
        stats = []
        for (boundary, accepted, limit), (_, x, c) in zip(expected, rows, strict=True):
            value, critical = float(x), float(c)
            assert math.isfinite(value) and abs(limit - critical) < 1e-10
            if boundary:
                assert abs(value - critical) < 1e-10
            else:
                assert accepted == (value <= critical)
            stats.append(value)
        if previous:
            assert max(abs(x-y) / max(1., abs(x), abs(y)) for x, y in zip(stats, previous, strict=True)) < 1e-10
        previous = stats
        print(language, len(rows), "Anderson-Rubin checks passed")


if __name__ == "__main__":
    action, location = sys.argv[1:]
    root = Path(location).resolve()
    local = (Path(__file__).resolve().parents[3] / "local").resolve()
    if action not in {"inputs", "verify"} or not root.is_relative_to(local):
        raise ValueError("Use inputs or verify and a prepared directory in this checkout's local directory.")
    for name, check in (("receipts", mean_checks), ("diagnostic", diagnostic_checks)):
        folder = root / name
        if not folder.is_dir() or folder.is_symlink():
            raise ValueError(f"Run prepare.py first for {name}.")
        check(folder, action == "inputs")
