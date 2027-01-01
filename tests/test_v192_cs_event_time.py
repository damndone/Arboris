"""A sensitivity interval needs identified unit-spaced event times around a shared reference."""

from dataclasses import replace
import json

import pytest

from test_v192_engine_versions import _rerun
from test_v192_sa_identification import norm, panel
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.contracts.model.result_versions import ResultVersionError, ResultVersions, VERSIONS_KEY
from workbench.econometrics.runner import run_cs_did
from workbench.engine.cs_attgt import CS_BASE_PERIOD_VALUES, CS_CONTROL_GROUP_VALUES, CS_EST_METHOD_VALUES
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results

PACKET = "model_results/cs_did_1.json"
KERNEL = "model_results/inference_kernels/cs_did_1.json"
EVIDENCE = "cs_did.json"


def cohort(*missing):
    data = panel()
    keep = (data.cohort == 2006) | (data.cohort.isna() & ~data.year.isin([2006 + t for t in missing]))
    return data[keep].reset_index(drop=True)


def estimate(data, **options):
    settings = dict(covariates=[], control_group="never", est_method="dr", base_period="universal",
                    anticipation=0, cluster_var=None, B=20, honest_did=True)
    return run_cs_did(norm(data), **{**settings, **options})


def unavailable(result, reason):
    assert set(result["honest_did"]) == {"rm", "sd"}
    for track in result["honest_did"].values():
        assert track["status"] == "not_available", "Never compress the time axis across an unidentified effect"
        assert reason in track["reason"]
        assert not ({"post_average", "per_event_time", "mbar_grid", "m_grid"} & set(track))


def test_a_missing_comparison_year_does_not_become_two_adjacent_effects():
    data = cohort(1)
    assert len(data) == 228
    result = estimate(data)
    assert result["aggregations"]["dynamic"]["event_time"] == [-6, -5, -4, -3, -2, 0, 2, 3]
    unavailable(result, "HONEST_EVENT_TIME_GAP")
    assert all("event time 1" in track["reason"] for track in result["honest_did"].values())
    check_sensitivity_identity(result)


@pytest.mark.parametrize("method", CS_EST_METHOD_VALUES)
@pytest.mark.parametrize("base", CS_BASE_PERIOD_VALUES)
@pytest.mark.parametrize("control", CS_CONTROL_GROUP_VALUES)
@pytest.mark.parametrize("missing", [(-3,), (0,), (1, 2)])
def test_gaps_in_either_direction_leave_all_main_results_byte_identical(method, base, control, missing):
    data = cohort(*missing)
    args = dict(control_group=control, base_period=base, est_method=method)
    new = estimate(data, method_version=2, **args)
    old = estimate(data, method_version=1, honest_did=False, **args)
    unavailable(new, "HONEST_EVENT_TIME_GAP")
    for event in missing:
        assert str(event) in new["honest_did"]["rm"]["reason"]
    for section in ("att_gt", "aggregations", "diagnostics", "metadata", "warnings"):
        assert json.dumps(new[section]) == json.dumps(old[section])
    assert "method_version" not in old["metadata"]
    assert "honest_did" not in old


@pytest.mark.parametrize("bad", [None, True, False, 0, 3, 1.5, "2"])
def test_unknown_method_never_silently_uses_either_rule(bad):
    with pytest.raises(ValueError, match="METHOD_VERSION"):
        estimate(cohort(), method_version=bad, honest_did=False)


def test_shifted_reference_is_named_instead_of_dropping_a_measured_period():
    result = estimate(cohort(), anticipation=1, method_version=2)
    assert -1 in result["aggregations"]["dynamic"]["event_time"]
    unavailable(result, "HONEST_REFERENCE_PERIOD")
    assert "-2" in result["honest_did"]["sd"]["reason"]
    assert "anticipation" in result["honest_did"]["sd"]["reason"].lower()


def test_continuity_requires_a_regular_axis_without_allocating_the_duration_of_a_gap():
    from workbench.engine.honest_did_adapter import event_time_problem

    assert event_time_problem([3, -2, 0, 1, -3, 2]) is None
    assert event_time_problem([-3, -2, -1, 0, 1]) is None
    assert "event time 0" in event_time_problem([-2, 1])
    assert "event time -2" in event_time_problem([-3, 0])
    assert "999999999999" in event_time_problem([-2, 0, 10**12])
    for bad in ([-2, 0, 0], [-2, 0, 0.5], [float("nan"), 0], [-2, float("inf")]):
        assert "HONEST_EVENT_TIME" in event_time_problem(bad)


def test_contiguous_sensitivity_is_identical_for_the_same_fixed_reference():
    data = cohort().query("year >= 2003 and year <= 2007")
    current = estimate(data, method_version=2)
    previous = estimate(data, method_version=1)
    varying = estimate(data, method_version=2, base_period="varying")
    for block in ("rm", "sd"):
        assert current["honest_did"][block]["status"] == "ok"
        assert current["honest_did"][block]["num_pre"] == 2
        assert [item["event_time"] for item in current["honest_did"][block]["per_event_time"]] == [0, 1]
    assert all("method_version" not in t and "sensitivity_base_period" not in t
               for t in previous["honest_did"].values())
    expected = {name: {**track, "method_version": 2, "sensitivity_base_period": "universal"}
                for name, track in previous["honest_did"].items()}
    assert current["honest_did"] == expected == varying["honest_did"]
    assert current["aggregations"]["dynamic"]["event_time"] == [-3, -2, 0, 1]
    assert varying["aggregations"]["dynamic"]["event_time"] == [-2, -1, 0, 1]
    assert varying["metadata"]["base_period"] == "varying"
    check_sensitivity_identity(varying)


def fit(folder, honest=True):
    root = create_project(folder, "synthetic").root
    source = folder / "panel.csv"
    cohort(1).to_csv(source, index=False)
    result = run_workflow(root, [source], mode="auto", model_type="cs_did", y="y", x=[], entity_col="unit",
                          time_col="year", did_mode="cohort", did_cohort_col="cohort", cs_control_group="never",
                          cs_est_method="dr", cs_base_period="universal", honest_did=honest)
    assert result["status"] == "completed"
    return root / "runs" / result["run_id"]


def test_version_readback_reports_and_child_are_bound_to_the_same_result(tmp_path):
    from workbench.services.manual_report_text import render_values
    from workbench.services.manual_reports import build_manual_report_draft

    root = fit(tmp_path)
    files = [PACKET, KERNEL, EVIDENCE]
    original = {name: (root / name).read_bytes() for name in files}
    record = json.loads((root / "run_inputs.json").read_bytes())
    receipt = record[VERSIONS_KEY]["cs_did_1"]
    assert receipt["method_version"] == 2
    assert json.loads(original[PACKET])[VERSIONS_KEY] == receipt
    unavailable(json.loads(original[EVIDENCE]), "HONEST_EVENT_TIME_GAP")
    [shown] = read_model_results(root)
    assert shown["method_version"] == 2
    notice = shown["method_notice"]
    assert all(s in notice for s in ("event time 1", "year", "y", "consecutive", "ATT"))
    assert "event time 1" in (root / "reports/report.html").read_text()
    draft = build_manual_report_draft(root)
    text = render_values(draft["text"], {item["id"]: item for item in draft["facts"]})
    section = text.split("### HonestDiD sensitivity")[1].split("\n## ")[0]
    assert section.count(notice) == 1, "Report one verified refusal for a shared cause"
    assert "HONEST_EVENT_TIME" not in section and "confidence level" not in section
    child = _rerun(root, {})
    for name in files:
        assert (root / name).read_bytes() == (child / name).read_bytes() == original[name]
    with pytest.raises(ResultVersionError, match="METHOD_VERSION_UNAVAILABLE"):
        ResultVersions.from_dict({**receipt, "method_version": 3}, model_id="cs_did_1")


def test_an_untagged_saved_analysis_needs_an_explicit_method_upgrade(tmp_path, monkeypatch):
    contract = MODEL_FAMILY_CONTRACTS["cs_did"]
    with monkeypatch.context() as patch:
        patch.setitem(MODEL_FAMILY_CONTRACTS, "cs_did", replace(contract, method_versions=(1,)))
        root = fit(tmp_path, honest=False)
    original = {name: (root / name).read_bytes() for name in (PACKET, KERNEL, EVIDENCE)}
    child = _rerun(root, {})
    assert all((child / name).read_bytes() == (root / name).read_bytes() == raw for name, raw in original.items())
    [saved] = read_model_results(root)
    assert saved["method_version"] == 1 and "sensitivity" in saved["method_notice"]
    upgraded = _rerun(root, {"method_version": "2"})
    [new] = read_model_results(upgraded)
    assert new["method_version"] == 2 and "method_notice" not in new
    data = json.loads((upgraded / EVIDENCE).read_bytes())
    assert "honest_did" not in data
    assert data["aggregations"] == json.loads(original[EVIDENCE])["aggregations"]


def test_an_unavailable_sensitivity_block_is_also_purely_additive():
    data = cohort(1)
    on = estimate(data, method_version=2)
    off = estimate(data, method_version=2, honest_did=False)
    unavailable(on, "HONEST_EVENT_TIME_GAP")
    assert "honest_did" not in off
    assert {k: v for k, v in on.items() if k != "honest_did"} == off


def check_sensitivity_identity(result):
    assert "method_version" not in result["metadata"]
    assert "sensitivity_base_period" not in result["metadata"]
    assert set(result["honest_did"]) == {"rm", "sd"}
    for track in result["honest_did"].values():
        assert track["method_version"] == 2
        assert track["sensitivity_base_period"] == "universal"


@pytest.mark.parametrize("base", CS_BASE_PERIOD_VALUES)
@pytest.mark.parametrize("gap", [True, False])
def test_only_the_sensitivity_tracks_own_their_version_and_reference(base, gap):
    data = cohort(1) if gap else cohort().query("2003 <= year <= 2007")
    on = estimate(data, base_period=base)
    off = estimate(data, base_period=base, honest_did=False, method_version=1)
    check_sensitivity_identity(on)
    assert {k: v for k, v in on.items() if k != "honest_did"} == off, (
        "Keep every ordinary result and its metadata unchanged when adding sensitivity")


def test_reruns_preserve_the_original_placement_of_sensitivity_settings(tmp_path, monkeypatch):
    from workbench import orchestrator

    with monkeypatch.context() as patch:
        def combined(*args, **options):
            options["combined_metadata"] = True
            return run_cs_did(*args, **options)

        patch.setattr(orchestrator, "run_cs_did", combined)
        root = fit(tmp_path)
    old = json.loads((root / EVIDENCE).read_bytes())
    assert old["metadata"]["method_version"] == 2
    assert old["metadata"]["sensitivity_base_period"] == "universal"
    child = _rerun(root, {})
    for name in (PACKET, KERNEL, EVIDENCE):
        assert (root / name).read_bytes() == (child / name).read_bytes()
    changed = _rerun(root, {"method_version": "2"})
    check_sensitivity_identity(json.loads((changed / EVIDENCE).read_bytes()))


def test_an_existing_consecutive_period_rule_keeps_its_saved_multi_gap_message():
    import numpy as np
    from workbench.engine.honest_did_adapter import honest_did_from_cs_dynamic

    agg = {"label": [-3, -2, 0, 3], "estimate": [0, 0, 1, 2], "component_if": np.eye(4)}
    old = honest_did_from_cs_dynamic(agg, row_cluster=np.arange(4), n_total=4, mbar_grid=[0], require_consecutive=True)
    assert old["rm"] == old["sd"] == {
        "status": "not_available", "reason": "HONEST_EVENT_TIME_GAP: no identified effect at event time 1, 2."
    }


@pytest.mark.parametrize("missing", [(-3, -2), (-4, 1), (0, 2)])
def test_renumbering_and_shuffling_units_cannot_hide_multiple_gaps(missing):
    data = cohort(*missing).sample(frac=1, random_state=637)
    data["unit"] += 10**10
    data["year"] += 10**8
    data["cohort"] += 10**8
    result = estimate(data)
    unavailable(result, "HONEST_EVENT_TIME_GAP")
    assert all(str(event) in result["honest_did"]["sd"]["notice"] for event in missing)


def test_unobserved_outcomes_count_as_an_unidentified_event():
    data = cohort()
    data.loc[data.cohort.isna() & (data.year == 2007), "y"] = float("nan")
    result = estimate(data)
    unavailable(result, "HONEST_EVENT_TIME_GAP")
    assert "event time 1" in result["honest_did"]["rm"]["notice"]


def test_empty_panels_and_lost_reference_groups_fail_before_sensitivity():
    with pytest.raises(ValueError, match="DID_"):
        estimate(cohort().head(0))
    with pytest.raises(ValueError, match="NO_VALID_CELLS"):
        estimate(cohort(-1))


def test_no_pretreatment_change_and_a_constant_outcome_are_separate_failures():
    data = cohort()
    for d, code in ((data[data.year >= 2005], "HONEST_NO_PRE_PERIODS"),
                    (data.assign(y=0), "HONEST_DEGENERATE_SIGMA")):
        result = estimate(d)
        for track in result["honest_did"].values():
            assert track["status"] == "not_available"
            assert code in track["reason"]
            assert "post_average" not in track


def test_the_main_result_and_report_disclose_the_reference_used_for_sensitivity(tmp_path):
    root = create_project(tmp_path, "synthetic").root
    source = tmp_path / "consecutive.csv"
    cohort().query("2003 <= year <= 2007").to_csv(source, index=False)
    result = run_workflow(root, [source], mode="auto", model_type="cs_did", y="y", x=[], entity_col="unit",
                          time_col="year", did_mode="cohort", did_cohort_col="cohort", cs_control_group="never",
                          cs_est_method="dr", cs_base_period="varying", honest_did=True)
    assert result["status"] == "completed"
    run = root / "runs" / result["run_id"]
    evidence = json.loads((run / EVIDENCE).read_bytes())
    assert evidence["metadata"]["base_period"] == "varying"
    check_sensitivity_identity(evidence)
    assert all(evidence["honest_did"][track]["status"] == "ok" for track in ("rm", "sd"))
    [shown] = read_model_results(run)
    notice = shown.get("method_notice", "")
    assert "Sensitivity" in notice and "before treatment" in notice, (
        "Tell the reader of the main result when only sensitivity uses a fixed comparison period")
    assert notice in (run / "reports/report.html").read_text()


def test_the_optional_analysis_alone_changes_the_default_method(tmp_path):
    root = fit(tmp_path, honest=False)
    record = json.loads((root / "run_inputs.json").read_bytes())
    assert "method_version" not in record[VERSIONS_KEY]["cs_did_1"], (
        "Keep the main estimator's identity when no sensitivity analysis was requested")
    assert "method_version" not in json.loads((root / PACKET).read_bytes())
    assert "method_version" not in json.loads((root / EVIDENCE).read_bytes())["metadata"]
    repeated = _rerun(root, {})
    for name in (PACKET, KERNEL, EVIDENCE):
        assert (root / name).read_bytes() == (repeated / name).read_bytes()
    from workbench.services.rerun_service import RerunServiceError

    with pytest.raises(RerunServiceError, match="honest_did"):
        _rerun(root, {"honest_did": True})
    folder = tmp_path / "with-sensitivity"
    folder.mkdir()
    child = fit(folder)
    current = json.loads((child / EVIDENCE).read_bytes())
    check_sensitivity_identity(current)
    unavailable(current, "HONEST_EVENT_TIME_GAP")
    assert {k: v for k, v in current.items() if k != "honest_did"} == json.loads((root / EVIDENCE).read_bytes())


@pytest.mark.parametrize("toggle", [False, "false", "0", None, ""])
def test_omitted_and_disabled_options_pin_the_unmodified_estimator(toggle):
    from workbench.estimation_engine.versions import pin_method

    form = {"model_type": "cs_did"}
    if toggle is not None:
        form["honest_did"] = toggle
    pin_method(form, None, None, {}, {})
    assert "method_version" not in form
    for key in ("sa_did", "ordinal_logit"):
        other = {"model_type": key}
        pin_method(other, None, None, {}, {})
        assert other["method_version"] == 2


def test_only_starting_a_new_optional_analysis_selects_its_current_version():
    from workbench.estimation_engine.versions import pin_method

    for enabled, expected in ((False, 2), (True, 1)):
        source = {"form": {"model_type": "cs_did", "honest_did": enabled}}
        form = {**source["form"], "honest_did": "true"}
        pin_method(form, source, "model:cs_did_1", {"honest_did": True}, {})
        assert form["method_version"] == expected


@pytest.mark.parametrize("value,enabled", [
    ("false", False), ("0", False), ("off", False), ("no", False),
    ("yes", True), ("1", True), ("on", True), ("True", True),
])
def test_accepted_toggle_spellings_choose_the_same_calculation_in_the_record_and_the_fit(tmp_path, value, enabled):
    root = fit(tmp_path, honest=value)
    record = json.loads((root / "run_inputs.json").read_bytes())
    result = json.loads((root / EVIDENCE).read_bytes())
    if enabled:
        unavailable(result, "HONEST_EVENT_TIME_GAP")
    assert ("honest_did" in result) is enabled
    assert record["form"]["honest_did"] == str(enabled).lower()
    assert record[VERSIONS_KEY]["cs_did_1"].get("method_version", 1) == (2 if enabled else 1)


@pytest.mark.parametrize("value", ["off", "no", "False", "0"])
def test_a_disabled_optional_calculation_does_not_count_as_an_unsupported_request(value):
    from workbench.contracts.model.setting_use import setting_use
    from workbench.run_request import RunRequestError

    assert "honest_did" not in setting_use("ols", {"honest_did": value})
    with pytest.raises(RunRequestError, match="honest_did"):
        setting_use("cs_did", {"honest_did": "typo"})


def test_switch_parsing_is_shared_with_models_whose_primary_method_has_changed(tmp_path):
    from pathlib import Path

    project = create_project(tmp_path, "SyntheticSA").root
    source = Path("tests/fixtures/sa_did/panel_balanced.csv")
    result = run_workflow(project, [source], mode="auto", model_type="sa_did", y="y", x=[], entity_col="id",
                          time_col="year", did_mode="cohort", did_cohort_col="cohort", honest_did="off")
    root = project / "runs" / result["run_id"]
    assert result["status"] == "completed"
    assert "honest_did" not in json.loads((root / "sa_did.json").read_bytes())
    record = json.loads((root / "run_inputs.json").read_bytes())
    assert record["form"]["honest_did"] == "false"
    assert record[VERSIONS_KEY]["sa_did_1"]["method_version"] == 2


@pytest.mark.parametrize("with_settings", [True, False])
def test_replay_uses_the_verified_historical_calculation_when_a_text_switch_disagrees(tmp_path, with_settings):
    from workbench.services.rerun_service import rerun_input_fingerprint, saved_rerun_inputs

    root = fit(tmp_path)
    source = root / "run_inputs.json"
    record = json.loads(source.read_bytes())
    record["form"]["honest_did"] = "false"
    if not with_settings:
        record.pop("setting_use")
    source.write_text(json.dumps(record))
    originals = {name: (root / name).read_bytes() for name in (PACKET, KERNEL, EVIDENCE, "run_inputs.json")}
    before = read_model_results(root)
    assert "recorded as off" in before[0]["method_notice"]
    assert "event time 1" in before[0]["method_notice"]
    bound = saved_rerun_inputs(root.parent.parent, root.name)
    assert bound["form"] == record["form"]
    assert rerun_input_fingerprint(bound) != rerun_input_fingerprint(record), (
        "Bind the registered sensitivity evidence as well as the original request to the reviewed rerun")
    child = _rerun(root, {})
    assert json.loads((child / "run_inputs.json").read_bytes())["form"]["honest_did"] == "true"
    assert read_model_results(root) == before
    for name, raw in originals.items():
        assert (root / name).read_bytes() == raw
        if name != "run_inputs.json":
            assert (child / name).read_bytes() == raw


@pytest.mark.parametrize("damaged", [PACKET, EVIDENCE])
def test_a_historical_switch_conflict_never_trusts_changed_evidence(tmp_path, damaged):
    from workbench.services.rerun_service import RerunServiceError

    root = fit(tmp_path)
    source = root / "run_inputs.json"
    record = json.loads(source.read_bytes())
    record["form"]["honest_did"] = "off"
    source.write_text(json.dumps(record))
    changed = root / damaged
    changed.write_bytes(changed.read_bytes() + b" ")
    runs = set(root.parent.iterdir())
    with pytest.raises(RerunServiceError, match="honest_did.*[Rr]estore"):
        _rerun(root, {})
    assert set(root.parent.iterdir()) == runs


def test_a_forged_switch_receipt_cannot_start_a_calculation(tmp_path):
    from workbench.services.rerun_service import rerun_input_fingerprint, saved_rerun_inputs

    root = fit(tmp_path, honest=False)
    source = root / "run_inputs.json"
    record = json.loads(source.read_bytes())
    expected = rerun_input_fingerprint(record)
    record["recorded_sensitivity"] = {"model_sha256": "1" * 64, "document_sha256": "2" * 64}
    source.write_text(json.dumps(record))
    verified = saved_rerun_inputs(root.parent.parent, root.name)
    assert "recorded_sensitivity" not in verified
    assert rerun_input_fingerprint(verified) == expected
    child = _rerun(root, {})
    assert (child / EVIDENCE).read_bytes() == (root / EVIDENCE).read_bytes()
    assert "honest_did" not in json.loads((child / EVIDENCE).read_bytes())


@pytest.mark.parametrize("requested,observed", [("false", True), ("yes", False), ("no", False), ("1", True)])
def test_a_partial_settings_list_cannot_overrule_the_registered_calculation(tmp_path, requested, observed):
    root = fit(tmp_path, honest=observed)
    source = root / "run_inputs.json"
    record = json.loads(source.read_bytes())
    record["form"]["honest_did"] = requested
    record["setting_use"] = {}
    source.write_text(json.dumps(record))
    child = _rerun(root, {})
    for name in (PACKET, KERNEL, EVIDENCE):
        assert (child / name).read_bytes() == (root / name).read_bytes(), (
            "Recover what ran from the registered calculation even when the old settings list is incomplete")


def test_failure_before_fitting_requires_no_sensitivity_evidence(tmp_path):
    from workbench.services.rerun_service import saved_rerun_inputs

    project = create_project(tmp_path, "SyntheticMissingBase").root
    source = tmp_path / "unsupported.csv"
    cohort(-1).to_csv(source, index=False)
    result = run_workflow(project, [source], mode="auto", model_type="cs_did", y="y", x=[], entity_col="unit",
                          time_col="year", did_mode="cohort", did_cohort_col="cohort", cs_control_group="never",
                          cs_est_method="dr", cs_base_period="universal", honest_did=False)
    root = project / "runs" / result["run_id"]
    assert result["status"] != "completed" and not (root / EVIDENCE).exists()
    source = root / "run_inputs.json"
    record = json.loads(source.read_bytes())
    record.pop("setting_use", None)
    source.write_text(json.dumps(record))
    assert saved_rerun_inputs(project, result["run_id"])["form"] == record["form"]
