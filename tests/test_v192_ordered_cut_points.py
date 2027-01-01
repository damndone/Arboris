"""Method version 2 of the ordered models reports cut points; version 1 showed the logs of their distances.

Measured on ed0ec21c2: with true cut points -1, 1 and 2.5 the table showed -0.98, 0.68 and 0.40, and the standard
errors, intervals and post-estimation tests described those numbers too.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pytest

from test_v192_engine_versions import _read, _rerun
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.orchestrator import run_workflow
from workbench.postestimation.registry import run_operation
from workbench.projects import create_project
from workbench.services.results_service import read_model_results

FOLDER = Path(__file__).parent / "fixtures" / "ordered_cut_points"
ORACLE = json.loads((FOLDER / "oracle.json").read_text())
PACKET, KERNEL = "model_results/ordinal_logit_1.json", "model_results/inference_kernels/ordinal_logit_1.json"
FAMILY = "ordinal_logit"


def _fit(tmp_path, outcome="five", link="logit"):
    tmp_path.mkdir(exist_ok=True)
    result = run_workflow(create_project(tmp_path, "p").root, [FOLDER / "ordered.csv"], mode="auto", model_type=FAMILY,
                          y=outcome, x=["x", "z"], model_options={"link": link})
    assert result["status"] == "completed", result
    return next(tmp_path.glob("*/runs/" + result["run_id"]))


@pytest.fixture(scope="module", params=list(ORACLE))
def case(request, tmp_path_factory):
    outcome, link = request.param.split()
    return ORACLE[request.param], _fit(tmp_path_factory.mktemp("ordered"), outcome, link)


@pytest.mark.parametrize("package", ["polr", "clm"])
def test_cut_points_and_their_errors_match_r(case, package) -> None:
    expected, run = case
    table, kernel = _read(run, PACKET)["coefficients"], _read(run, KERNEL)
    errors = dict(zip(kernel["param_names"], np.sqrt(np.diag(kernel["vcov"]))))
    for name, estimate in expected[package]["estimate"].items():
        error = expected[package]["std_error"][name]
        for value, spread in ((table[name]["estimate"], table[name]["std_error"]),
                              (kernel["params"][kernel["param_names"].index(name)], errors[name])):
            assert value == pytest.approx(estimate, abs=1e-3 * error) and spread == pytest.approx(error, rel=1e-3)
        assert table[name]["ci_lower"] == pytest.approx(estimate - 1.959963984540054 * error, abs=3e-3 * error)


def test_a_test_between_cut_points_is_about_their_distance(case) -> None:
    expected, run = case
    first, second = sorted(name for name in expected["clm"]["estimate"] if "/" in name)[:2]
    result = run_operation("lincom", [_read(run, KERNEL)], {"terms": {second: 1, first: -1}})
    distance = expected["clm"]["estimate"][second] - expected["clm"]["estimate"][first]
    assert result["estimate"] == pytest.approx(distance, rel=1e-3)


def _released(monkeypatch, tmp_path):
    contract = MODEL_FAMILY_CONTRACTS[FAMILY]
    with monkeypatch.context() as patch:
        patch.setitem(MODEL_FAMILY_CONTRACTS, FAMILY, replace(contract, method_versions=(1,)))
        return _fit(tmp_path)


def test_a_saved_fit_reruns_unchanged_with_a_notice_and_can_be_upgraded(tmp_path, monkeypatch) -> None:
    old = _released(monkeypatch, tmp_path)
    again = _rerun(old, {})
    for path in (PACKET, KERNEL):
        assert (old / path).read_bytes() == (again / path).read_bytes()
    [shown] = read_model_results(again)
    assert shown["method_version"] == 1 and "log of its distance" in shown["method_notice"]
    held = [_read(old, PACKET)["coefficients"][name]["estimate"] for name in ("1/2", "2/3", "3/4", "4/5")]
    new = _rerun(old, {"method_version": "2"})
    [shown] = read_model_results(new)
    assert shown["method_version"] == 2 and "method_notice" not in shown
    cuts = [_read(new, PACKET)["coefficients"][name]["estimate"] for name in ("1/2", "2/3", "3/4", "4/5")]
    assert cuts == pytest.approx(np.cumsum([held[0], *np.exp(held[1:])]), abs=1e-12)


def test_only_the_cut_points_differ_between_the_versions(tmp_path, monkeypatch) -> None:
    old, new = _read(_released(monkeypatch, tmp_path / "a"), PACKET), _read(_fit(tmp_path / "b"), PACKET)
    for field in ("odds_ratios", "predicted_probabilities", "marginal_effects", "outcome_levels", "nobs"):
        assert old[field] == new[field]
    assert all(old["coefficients"][name] == new["coefficients"][name] for name in ("x", "z", "1/2"))

