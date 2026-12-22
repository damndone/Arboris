"""Conditional treatment-design discovery through the outbound panel advice."""
import json
from pathlib import Path

import pandas as pd
import pytest

from tests.test_v192_advisor_design import facts, families, panel
from workbench.agent.prefetch_design import project_guarded_prefetch
from workbench.agent.workflow_contracts import validate_model_genesis_spec
from workbench.econometrics.panel_iv import run_iv_2sls
from workbench.artifacts import initialize_artifact_index
from workbench.engine.context import DataHandle, ModelingContext, RunEnv
from workbench.engine.packs.v186_model_families.runtime import model_handlers
from workbench.profiling import profile_frame
from workbench.contracts.model.family import DID_MODE_VALUES
from workbench.design_advisor import advise_design, assess_method_choice
from workbench.agent.initial_plan_facts import facts_message
from workbench.egress import INITIAL_PLAN_FACTS_SCHEMA


def outbound(data):
    data["schema"] = INITIAL_PLAN_FACTS_SCHEMA
    message = {"role": "system", "name": "workbench_initial_plan", "content": facts_message(data, "Prefetched.")}
    return json.loads(project_guarded_prefetch(message)["content"])["context"]["observations"]["design_advice"]


def test_panel_discovery_exposes_alternative_valid_inputs_without_binding_roles():
    data = panel()
    data["dataset"]["columns"] = [column for column in data["dataset"]["columns"]
                                  if column["name"] not in ("exposed", "after")]
    data["dataset"]["column_count"] = len(data["dataset"]["columns"])
    advice = outbound(data)
    assert [item["family"] for item in advice["candidates"]] == ["panel_ols"]
    assert advice["needs_confirmation"] == []
    data["design"]["requested_family"] = "did"
    advice = outbound(data)
    assert advice["candidates"] == []
    text = json.dumps(advice)
    modes = {"cohort": {"did_cohort_col": "cohort"}, "two_by_two": {"did_treat_col": "g", "did_post_col": "p"},
             "status": {"did_status_col": "d"}}
    assert set(modes) == set(DID_MODE_VALUES)
    for mode, fields in modes.items():
        assert f"did_mode={mode}" in text and all(field in text for field in fields)
        spec = {"model_family": "did", "did_mode": mode, "entity_col": "company", "time_col": "period",
                "branches": [{"branch_id": "estimate", "outcome": "target", "predictors": []}], **fields}
        assert validate_model_genesis_spec(spec).family == "did"
    assert "benchmark" in text and "absorbing" in text
    assert "did_cohort_col" not in advise_design(data)["basis"]


def test_staggered_cohort_keeps_primary_estimators_and_allows_explained_twfe_comparison():
    data = panel(treatment_timing="staggered", did_cohort_col="cohort")
    advice = outbound(data)
    assert [item["family"] for item in advice["candidates"]] == ["cs_did", "sa_did"]
    text = json.dumps(advice)
    for phrase in ("cohort_col", "did_cohort_col", "did_mode", "benchmark", "heterogeneous", "Bacon"):
        assert phrase in text
    signed = advise_design(data)
    with pytest.raises(ValueError, match="Explain why"):
        assess_method_choice(signed, "did")
    assert assess_method_choice(signed, "did", reason="Requested TWFE benchmark")["status"] == "override"


def test_switching_status_cannot_be_promoted_to_absorbing_twfe():
    advice = outbound(panel(treatment_timing="switching", did_status_col="exposed"))
    assert [item["family"] for item in advice["candidates"]] == ["dcdh"]
    assert "TWFE" not in json.dumps(advice)

@pytest.mark.parametrize(("measurement", "expected"), [
    ("continuous", ["panel_ols"]), ("count", ["poisson", "negative_binomial"]),
])
def test_company_productivity_panel_has_no_adoption_prompt(measurement, expected):
    from tests.test_v192_advisor_design import facts

    data = facts(measurement, columns=("firm", "quarter", "investment"), structure="panel")
    data["panel"] = {"entity_col": "firm", "time_col": "quarter"}
    advice = outbound(data)
    assert [item["family"] for item in advice["candidates"]] == expected
    assert "did_mode" not in json.dumps(advice)
    assert all("treatment" not in line for line in advice["needs_confirmation"])


def first_advice(frame, roles, *, omit_dtype=None):
    data = facts(**roles)
    profile = profile_frame(frame)
    columns = [{"name": name, **{k: col[k] for k in ("dtype", "unique_count", "missing_rate")}}
               for name, col in profile["columns"].items()]
    for col in columns:
        if col["name"] == omit_dtype:
            col.pop("dtype")
    data["dataset"] = {"row_count": len(frame), "columns": columns}
    return outbound(data)


@pytest.mark.parametrize("encoding", ["labels", "numeric_text", "numeric", "boolean", "unknown"])
def test_iv_instrument_conversion_before_fit(encoding):
    frame = pd.read_csv(Path(__file__).parent / "fixtures/admission/iv_2sls/data.csv")
    frame = frame.rename(columns={"y": "target", "xe": "exposure", "z": "assignment"})
    flag = frame.assignment > 0
    if encoding == "labels":
        frame["assignment"] = flag.map({True: "east", False: "west"})
    if encoding == "numeric_text":
        frame["assignment"] = frame.assignment.astype(str)
    if encoding == "boolean":
        frame["assignment"] = flag
    roles = {"iv_endog": ["exposure"], "iv_instruments": ["assignment"]}
    args = (frame, "target", ["x1"], roles["iv_endog"], roles["iv_instruments"], "iv")
    if encoding == "labels":
        with pytest.raises(ValueError, match="full column rank"):
            run_iv_2sls(*args)
    else:
        primary, _ = run_iv_2sls(*args)
        assert primary["nobs"] == len(frame)
    advice = first_advice(frame, roles, omit_dtype="assignment" if encoding == "unknown" else None)
    assert families(advice) == ["iv_2sls"]
    checks = " ".join(advice["needs_confirmation"])
    assert ("assignment" in checks and "numeric" in checks) == (encoding in {"labels", "numeric_text", "unknown"})


@pytest.mark.parametrize(("levels", "completed", "check_coding"), [
    ((0, 1), True, True), ((1, 2), False, True), (("censored", "event"), False, True),
    (("0", "1"), True, True), ((False, True), True, False), ((1, 1), True, True),
    ((0, 0), False, True),
])
def test_cox_checks_actual_event_codes_and_preserves_all_event_designs(tmp_path, levels, completed, check_coding):
    frame = pd.DataFrame({"target": list(range(1, 9)) * 8, "exposure": [float(i % 5) for i in range(64)],
                          "status": [levels[i] for i in (1, 1, 0, 1, 0, 1, 0, 1)] * 8})
    initialize_artifact_index(tmp_path)
    ctx = ModelingContext(data=DataHandle.of(frame, artifact_id="cleaned_dataset", provenance=()),
                          y_col="target", x_cols=["exposure"], artifacts={"_normalized_y": "target",
                          "_normalized_x": ["exposure"], "_model_options": {"event_column": "status"}})
    fit = model_handlers()["survival_cox"].fit
    env = RunEnv(tmp_path, "study", None)
    if completed:
        _, primary, _ = fit(ctx, env)
        assert primary["nobs"] == len(frame)
    else:
        cause = "Unable to parse string" if isinstance(levels[0], str) else "MUST_BE_BINARY_WITH_AN_EVENT"
        with pytest.raises(ValueError, match=cause):
            fit(ctx, env)
    advice = first_advice(frame, {"event_col": "status", "duration_col": "target"})
    assert families(advice) == ["survival_cox"]
    checks = " ".join(advice["needs_confirmation"])
    assert ("status" in checks and "0/1" in checks) == check_coding
