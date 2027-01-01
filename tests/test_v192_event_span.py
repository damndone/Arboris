"""An absent event range must never become a dense array or an estimable adjacent contrast."""

import json

import numpy as np
import pytest

from test_v192_cs_event_time import cohort
from test_v192_engine_versions import _rerun
from test_v192_sa_identification import norm
from workbench.econometrics.runner import run_sa_did
from workbench.engine import honest_did_adapter as adapter
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results


def sparse(event):
    d = cohort()
    end = d.year.max() if event >= 0 else d.year.min()
    d.loc[d.year == end, "year"] = int(d.cohort.dropna().iloc[0]) + event
    return d


def diagnose(labels):
    n = len(labels)
    agg = dict(label=labels, estimate=np.zeros(n), component_if=np.zeros((3, n)))
    return adapter.honest_did_from_cs_dynamic(
        agg, row_cluster=np.array([1, 2, 3]), n_total=3, mbar_grid=[0], require_consecutive=True)


def block_dense_axis(monkeypatch):
    arange = np.arange

    def checked(start, stop=None, *args, **kwargs):
        if stop is not None and abs(stop - start) > 4096:
            raise AssertionError("Inspect only consecutive observed labels. Do not allocate missing event times.")
        return arange(start, *(() if stop is None else (stop,)), *args, **kwargs)

    monkeypatch.setattr(adapter.np, "arange", checked)


def unavailable(result, problem="HONEST_EVENT_TIME_GAP"):
    assert result["rm"] == result["sd"]
    for key in ("rm", "sd"):
        assert result[key]["status"] == "not_available"
        assert result[key]["reason"].startswith(problem)
        assert "post_average" not in result[key]
    return result["rm"]["reason"]


@pytest.mark.parametrize("far", [10**12, 2**53 + 1, np.int64(2**63 - 1), np.uint64(2**64 - 1)])
def test_a_sparse_axis_is_bounded_by_observed_times_even_beyond_double_precision(monkeypatch, far):
    block_dense_axis(monkeypatch)
    far = int(far)
    reason = unavailable(diagnose([far, -2, -far, 0, 1]))
    assert f"{1-far} through -3" in reason and f"2 through {far-1}" in reason
    assert len(reason) < 180
    assert reason == unavailable(diagnose([1, -far, 0, -1, far, -2]))


@pytest.mark.parametrize("labels", [
    (-2, 0, 0), (-2, -1, -1, 0), (-3, -2.25, 0), (-2, "0", 1), (-2, False, 1),
    (-2, np.bool_(True), 0), (-2, np.nan, 0), (-2, np.inf, 0), (-2, None, 1),
    (-2, 10**500, 0), (-2, 0, float("nan")), (-2, float("-inf"), 1),
])
def test_invalid_observations_disable_both_tracks_without_throwing(monkeypatch, labels):
    block_dense_axis(monkeypatch)
    reason = unavailable(diagnose(labels), "HONEST_EVENT_TIME_INVALID")
    assert "distinct whole event times" in reason


def test_empty_inputs_and_inconsistent_label_counts_are_not_interval_requests():
    unavailable(diagnose([]), "HONEST_BAD_INPUT")
    for shape, beta, groups in (((2, 1), [1], [1, 2]), ((2, 2), [1], [1, 2]), ((0, 2), [1, 2], []),
                                ((2, 2), [1, 2], 0)):
        dynamic = dict(label=[-2, 0], estimate=beta, component_if=np.zeros(shape))
        result = adapter.honest_did_from_cs_dynamic(dynamic, row_cluster=groups, n_total=2, mbar_grid=[0],
                                                     require_consecutive=True)
        unavailable(result, "HONEST_BAD_INPUT")


@pytest.mark.parametrize("labels,detail", [
    ([-4, -2, 0, 3], "-3, 1, 2"), ([-2, 0, 1, 4], "2, 3"),
    ([-2, 1], "0"), ([2], "0, 1"), ([-4], "-3, -2"), ([-3, 0], "-2"),
])
def test_small_gaps_still_list_the_exact_missing_periods(labels, detail):
    assert unavailable(diagnose(labels)) == f"HONEST_EVENT_TIME_GAP: no identified effect at event time {detail}."


@pytest.mark.parametrize("end,missing", [(513, "3 through 512"), (-516, "-515 through -6")])
def test_effects_do_not_change_when_sensitivity_has_no_support(end, missing):
    data = sparse(end).sample(frac=1, random_state=3)
    result = run_sa_did(norm(data.copy()), cluster_var=None, method_version=2, B=20, honest_did=True)
    reason = unavailable(result.pop("honest_did"))
    assert missing in reason and len(reason) < 120
    baseline = run_sa_did(norm(data.copy()), cluster_var=None, method_version=2, B=20)
    assert json.dumps(result, allow_nan=False) == json.dumps(baseline, allow_nan=False)


def test_a_real_extreme_calendar_does_not_reach_the_dense_allocator(monkeypatch):
    block_dense_axis(monkeypatch)
    result = run_sa_did(norm(sparse(10**12)), cluster_var=None, method_version=2, B=20, honest_did=True)
    assert "3 through 999999999999" in unavailable(result["honest_did"])
    assert len(result["att_gt"]) == 9


def fit(folder, end=513):
    root = create_project(folder, "SyntheticSpan").root
    source = folder / "example.csv"
    sparse(end).to_csv(source, index=False)
    result = run_workflow(root, [source], mode="auto", model_type="sa_did", y="y", x=[], entity_col="unit",
                          time_col="year", did_mode="cohort", did_cohort_col="cohort", honest_did=True)
    assert result["status"] == "completed"
    return root / "runs" / result["run_id"]


def test_the_explanation_and_the_primary_effect_survive_ordinary_replay(tmp_path):
    root = fit(tmp_path)
    before = read_model_results(root)
    original = {name: (root/name).read_bytes() for name in (
        "model_results/sa_did_1.json", "model_results/inference_kernels/sa_did_1.json", "sa_did.json")}
    document = json.loads(original["sa_did.json"])
    tracks = document["honest_did"]
    assert "3 through 512" in unavailable(tracks)
    for track in tracks.values():
        assert track["event_time_format"] == 2
        assert all(s in track["notice"] for s in ("3 through 512", "year", "y", "unit", "consecutive", "ATT"))
    assert before[0]["coefficients"]["ATT"]["estimate"] == document["aggregations"]["simple"]["overall"]
    child = _rerun(root, {})
    assert before == read_model_results(child)
    for name, contents in original.items():
        assert (child/name).read_bytes() == (root/name).read_bytes() == contents


def with_half_period():
    import pandas as pd

    data = cohort().query("2003 <= year <= 2007")
    half = data.query("year == 2006").assign(year=2006.5)
    return pd.concat([data, half.assign(y=half.y*1.2+half.unit%3)], ignore_index=True).sort_values(["unit", "year"])


def test_whole_periods_do_not_hide_an_extra_half_period():
    data = with_half_period()
    result = run_sa_did(norm(data), cluster_var=None, method_version=2, B=20, honest_did=True)
    assert result["aggregations"]["dynamic"]["event_time"] == [-3, -2, 0, 0.5, 1]
    unavailable(result["honest_did"], "HONEST_EVENT_TIME_INVALID")


def test_legacy_refusal_is_bound_to_verified_support_and_only_the_old_diagnostic(tmp_path, monkeypatch):
    from workbench.engine.stages import estimation_fits
    from workbench.services.effect_evidence import saved_event_support

    with monkeypatch.context() as patch:
        patch.setattr(estimation_fits, "describe_event_support", lambda *args, **kwargs: None)
        prior = adapter.event_time_problem
        def historical(labels, **options):
            message = prior(labels, **options)
            return message.replace("3 through 512", ", ".join(map(str, range(3, 513)))) if message else None
        patch.setattr(adapter, "event_time_problem", historical)
        root = fit(tmp_path)
    old = (root/"sa_did.json").read_bytes()
    assert "511, 512." in unavailable(json.loads(old)["honest_did"])
    child = _rerun(root, {})
    assert (child/"sa_did.json").read_bytes() == old
    legacy = saved_event_support(child, "sa_did")
    assert legacy is not None
    changed = run_sa_did(norm(sparse(700)), cluster_var=None, method_version=2, B=20, honest_did=True,
                         saved_support=legacy)
    assert "3 through 699" in unavailable(changed["honest_did"])
    assert (root/"sa_did.json").read_bytes() == old


def test_an_unverified_legacy_choice_cannot_open_a_gap():
    data = sparse(513)
    original = run_sa_did(norm(data.copy()), cluster_var=None, method_version=2, B=20)
    labels = tuple(original["aggregations"]["dynamic"]["event_time"])
    with pytest.raises(ValueError, match="verified"):
        run_sa_did(norm(data.copy()), cluster_var=None, method_version=2, B=20, honest_did=True,
                   saved_support=(labels, None))


def test_non_iterable_labels_and_inconsistent_shapes_are_not_calculated():
    for labels in (None, 0, np.array(-1)):
        dynamic = dict(label=labels, estimate=[0, 1], component_if=np.eye(2))
        result = adapter.honest_did_from_cs_dynamic(dynamic, row_cluster=[0, 1], n_total=2, mbar_grid=[0],
                                                     require_consecutive=True)
        unavailable(result, "HONEST_BAD_INPUT")


def test_an_old_uneven_calendar_preserves_eligibility_only_on_its_original_support():
    labels = [-3.0, -2.0, 0.0, .5, 1.0]
    previous = adapter.RecordedEventSupport(tuple(labels), None)
    assert adapter.event_time_problem(labels, saved=previous) is None
    assert adapter.event_time_problem(labels).startswith("HONEST_EVENT_TIME_INVALID")
    assert adapter.event_time_problem(labels+[2], saved=previous).startswith("HONEST_EVENT_TIME_INVALID")
    actual_gap = [-2., 0., 2.]
    assert adapter.event_time_problem(actual_gap, saved=adapter.RecordedEventSupport(tuple(actual_gap), None))


def test_missing_source_evidence_does_not_authorize_a_legacy_calculation(tmp_path):
    from workbench.services.effect_evidence import SensitivityEvidenceError, saved_event_support

    root = fit(tmp_path)
    child = _rerun(root, {})
    path = root/"sa_did.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(SensitivityEvidenceError, match="verify.*Restore"):
        saved_event_support(child, "sa_did")


def test_a_saved_uneven_axis_with_no_pre_period_keeps_its_old_refusal(tmp_path, monkeypatch):
    root = create_project(tmp_path, "BeforeSupportCheck").root
    data = with_half_period().query("year >= 2005")
    path = tmp_path/"panel.csv"
    data.to_csv(path, index=False)
    with monkeypatch.context() as patch:
        patch.setattr(adapter, "event_time_problem", lambda labels, **settings: None)
        result = run_workflow(root, [path], mode="auto", model_type="sa_did", y="y", x=[], entity_col="unit",
                              time_col="year", did_mode="cohort", did_cohort_col="cohort", honest_did=True)
    assert result["status"] == "completed"
    source = root/"runs"/result["run_id"]
    old = (source/"sa_did.json").read_bytes()
    assert all(track["status"] == "not_available" and "HONEST_NO_PRE" in track["reason"]
               for track in json.loads(old)["honest_did"].values())
    child = _rerun(source, {})
    assert (child/"sa_did.json").read_bytes() == old


@pytest.mark.parametrize("periods", ["remote", "fraction"])
def test_primary_result_readers_show_the_same_refusal_and_preserve_controls(tmp_path, periods):
    from workbench.services.manual_report_text import render_values
    from workbench.services.manual_reports import build_manual_report_draft
    from workbench.services.results_service import read_verified_model_results

    project = create_project(tmp_path, "SyntheticNotice").root
    data = sparse(10**12) if periods == "remote" else with_half_period()
    path = tmp_path / "study.csv"
    data.assign(baseline=data.unit % 5).to_csv(path, index=False)
    result = run_workflow(project, [path], mode="auto", model_type="sa_did", y="y", x=["baseline"],
                          entity_col="unit", time_col="year", did_mode="cohort", did_cohort_col="cohort",
                          honest_did=True)
    assert result["status"] == "completed"
    root = project / "runs" / result["run_id"]
    packet = root / "model_results/sa_did_1.json"
    original = packet.read_bytes()
    notice = json.loads((root / "sa_did.json").read_bytes())["honest_did"]["rm"]["notice"]
    for read in (read_model_results, read_verified_model_results):
        shown, = read(root)
        message = shown.get("method_notice", "")
        assert "Controls not used by this estimator: baseline" in message
        assert message.count(notice) == 1, "Disclose the verified interval refusal beside the primary ATT"
    draft = build_manual_report_draft(root)
    text = render_values(draft["text"], {item["id"]: item for item in draft["facts"]})
    assert text.split("### HonestDiD sensitivity")[1].split("\n## ")[0].count(notice) == 1
    assert packet.read_bytes() == original
    assert notice not in json.loads(original).get("method_notice", "")
