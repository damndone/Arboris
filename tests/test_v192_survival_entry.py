import json

import numpy as np
import pandas as pd
import pytest

from workbench.contracts.model import result_versions
from workbench.engine.packs.v186_model_families.runtime import _at_risk_counts
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def records(shift=0):
    i = np.arange(48)
    return pd.DataFrame(dict(duration=i % 8 + 2, entry=np.where(i < 24, 0., i % 8 + 1 + shift),
                             event=((i // 8 + i % 8) % 4 != 0).astype(int), group=i % 5 < 2,
                             x=(i % 5 - 2) / 3 + (i >= 24)))


def run(root, data, ties, delayed=True):
    path = root / "patient.csv"
    data.to_csv(path, index=False)
    project = create_project(root, "entry").root
    options = dict(event_column="event", group_column="group", ties=ties)
    if delayed:
        options["entry_column"] = "entry"
    result = run_workflow(project, [path], mode="explicit", model_type="survival_cox",
                          y="duration", x=["x"], model_options=options)
    folder = project / "runs" / result["run_id"]
    assert result["status"] == "completed", (folder / "errors.json").read_text()[:450]
    return (json.loads((folder / "model_results/survival_cox_1.json").read_bytes()),
            json.loads((folder / "survival/evidence.json").read_bytes()))


REFERENCE = {
    "efron": ((.8659747637636129, .2648937524972668, .001078749096691494),
              (.4407437389775561, .2477449525059357, .07523614323292732)),
    "breslow": ((.7219693384174487, .25783362226306, .005108100045527378),
                (.3974366639192248, .2479110158646633, .1089032162038999)),
}


@pytest.mark.parametrize("ties", REFERENCE)
@pytest.mark.parametrize("shift", [0, -.2, .2])
@pytest.mark.parametrize("policy", [6, 7])
def test_r_and_stata_same_risk_sets_for_estimation_tables_curves_and_group_test(tmp_path, ties, shift, policy, monkeypatch):
    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", policy)
    data = records(shift)
    model, evidence = run(tmp_path, data, ties)
    x = model["coefficients"]["x"]
    expected = REFERENCE[ties][int(shift < 0)]
    np.testing.assert_allclose([x["estimate"], x["std_error"], x["p_value"]], expected, atol=1e-12, rtol=0)
    assert x["hazard_ratio"] == pytest.approx(np.exp(expected[0]), abs=1e-12)
    observed = variance = 0.
    for row in evidence["risk_set"]:
        t = row["time"]
        at_risk = (data.entry < t) & (t <= data.duration)
        events = (data.duration == t) & (data.event == 1)
        n, m, d = at_risk.sum(), (at_risk & data.group).sum(), events.sum()
        assert row["at_risk"] == n and row["events"] == d
        observed += (events & data.group).sum() - d * m / n
        variance += d * (n - d) * m * (n - m) / (n * n * (n - 1))
    assert evidence["log_rank"]["statistic"] == pytest.approx(observed ** 2 / variance, abs=1e-12)
    product = {}
    for row in evidence["kaplan_meier"]:
        t, g = row["time"], row["group"]
        group = data[data.group.astype(str) == g]
        n = ((group.entry < t) & (t <= group.duration)).sum()
        assert row["n_at_risk"] == n
        product[g] = product.get(g, 1) * (1 - group.loc[group.duration == t, "event"].sum() / n)
        assert row["survival"] == pytest.approx(product[g], abs=1e-14)
    assert abs(sum(evidence["schoenfeld"][0]["residuals"])) < 1e-10
    assert model["fit_policy_version"] == policy


def test_efron_residuals_use_the_tied_death_average_without_delayed_entry(tmp_path):
    _, evidence = run(tmp_path, records(), "efron", delayed=False)
    assert abs(sum(evidence["schoenfeld"][0]["residuals"])) < 1e-10


def test_only_strict_predecessor_enters_at_adjacent_representable_times():
    points = np.array([np.nextafter(3., 0.), 3., np.nextafter(3., 4.), 4.])
    assert _at_risk_counts(points, np.array([3., 4., 4.]), points[:3]).tolist() == [0, 1, 1, 2]


@pytest.mark.parametrize("ties", REFERENCE)
def test_saved_inclusive_risk_policy_replays_unchanged(tmp_path, monkeypatch, ties):
    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 5)
    model, evidence = run(tmp_path, records(), ties)
    assert "fit_policy_version" not in model
    assert evidence["risk_set"][0]["at_risk"] == 30
    assert model["coefficients"]["x"]["estimate"] == pytest.approx(REFERENCE[ties][1][0], abs=1e-12)


@pytest.mark.parametrize("start", [-1., 2., np.inf])
def test_invalid_entry_names_both_clocks_and_the_constraint(start):
    from types import SimpleNamespace
    from workbench.engine.packs.v186_model_families.runtime import fit_survival

    data = records()
    data.loc[0, "entry"] = start
    ctx = SimpleNamespace(data=SimpleNamespace(frame=data), artifacts={
        "_normalized_y": "duration", "_normalized_x": ["x"],
        "_model_options": {"entry_column": "entry", "event_column": "event"},
    })
    with pytest.raises(ValueError, match="entry.*before.*duration"):
        fit_survival(ctx, None)


def test_disjoint_clocks_keep_the_fit_and_explain_the_missing_group_comparison(tmp_path):
    data = records()
    data["group"] = data.index >= 24
    data.loc[data.group, ["entry", "duration"]] += 15
    data.loc[0, "entry"] = np.nan
    model, evidence = run(tmp_path, data, "efron")
    assert model["nobs"] == 47
    assert evidence["log_rank"]["status"] == "unavailable"
    assert "group" in evidence["log_rank"]["reason"] and "overlap" in evidence["log_rank"]["reason"]


def test_refuse_coalescing_distinct_times_during_conversion():
    from workbench.engine.packs.v186_model_families.runtime import _survival_clock

    with pytest.raises(ValueError, match="Rebase calendar"):
        _survival_clock(pd.DataFrame({"calendar": [2**60, 2**60 + 1]}), "calendar")
