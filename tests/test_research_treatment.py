"""One declaration from manual review and stdio to the verified estimator receipt."""
import json

import pytest

from tests.test_agent_plan_preflight import _execute_tool
from tests.test_manual_operations import _confirm, client
from tests.test_research_intents import target
from tests.test_treatment_effects_pack import _frame
from tests.test_v192_agent_chain_two_period import confirm, design_fixture
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import catalog, compile_intent, summary


INTENT = {"design": "treatment_effect", "treatment": "arm", "outcome": "score",
          "covariates": ["age"], "estimand": "ATT", "method": "aipw"}


def sample():
    frame = _frame(90, 47)[0].rename(columns={"t": "arm", "y": "score", "x": "age"})
    frame.loc[0, "age"] = None
    return frame


@pytest.mark.parametrize("intent", [INTENT, {"design": "compare_means", "outcome": "score", "group": "arm"}])
def test_bound_design_reuses_verified_frame_for_pack_and_statistical_preflight(tmp_path, monkeypatch, intent):
    from cProfile import Profile
    from workbench.data_operations.casts import _resolve_data_column_cast_source

    case = design_fixture(tmp_path, monkeypatch, sample())
    case.orchestrator.read_only_runner = None
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": intent}
    with Profile() as calls:
        proposed = _execute_tool(case, "run_operation", args)
    assert proposed.ok and proposed.output["requires_confirmation"], proposed
    reads = sum(e.callcount for e in calls.getstats() if e.code == _resolve_data_column_cast_source.__code__)
    assert reads == 1, "Reuse the verified design frame through preflight and discard it before admission"


def test_same_intent_via_local_mcp_review_and_agent_execution(tmp_path, monkeypatch, client):
    from workbench.mcp_client import connect

    case = design_fixture(tmp_path, monkeypatch, sample())
    root = str(case.project_root)
    http = client.get("/research/intents").json()["intents"]
    design = next(item for item in http if item["id"] == INTENT["design"])
    with connect(root, case.run_id, "stage:source", case.artifact_id) as remote:
        name = "arboris_preview_treatment_effect"
        schema = next(t for t in remote.list_tools() if t["name"] == name)["inputSchema"]
        assert schema == design["schema"]
        assert remote.call_tool(name, dict(INTENT, method="guess"))["isError"]
        response = remote.call_tool(name, INTENT)
        assert not response["isError"], response
        request = response["structuredContent"]["request_id"]
        draft = client.get("/research/preview", params={"project_root": root, "request_id": request}).json()
        assert draft["confirmation_required"] and not draft["operation_record_id"]
        assert "results" not in draft["research"]
        done = _confirm(client, root, draft).json()
        assert done["status"] == "completed", done.get("error")
        status = remote.call_tool("arboris_status", {"request_id": request})["structuredContent"]
        assert status["status"] == "completed"
        assert set(status) == {"request_id", "status", "steps"}
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": INTENT}
    proposed = _execute_tool(case, "run_operation", args)
    assert proposed.ok and proposed.output["requires_confirmation"], proposed
    proposal = proposed.output["proposal"]
    assert proposal["changes"]["steps"][0]["spec"] == draft["steps"][0]["spec"]
    record = confirm(case, proposed)
    assert record.status == "completed", record.error
    results = case.orchestrator.context_provider.executed_workflow_results(record)
    receipt = results[0]["research"]
    assert receipt["includes_model"] and set(receipt["columns"]) == {"score", "arm", "age"}
    assert receipt["minimum_cell_size"] > 1
    manual = {r["label"]: r["value"] for r in done["research"]["results"]}
    actual = {r["label"]: r["value"] for r in receipt["results"] if r["refs"]}
    assert manual == actual and actual["Observations used"] == 89
    assert actual["Inference"] == "Influence function (no bootstrap)"
    assert actual["ATT"] == results[0]["artifacts"][0]["result"]["result"]["estimate"]
    from dataclasses import replace
    step, = record.changes["steps"]
    legacy = {k: v for k, v in step.items() if k not in {"depends_on", "expected_artifacts"}}
    for extra in ({}, {"depends_on": ["other"]}, {"expected_artifacts": ["other"]}, {"unknown": True}):
        saved = replace(record, changes={"steps": [{**legacy, **extra}]})
        rows = summary(case.project_root, record.preconditions["research"], saved).get("results")
        assert rows == (receipt["results"] if not extra else None)
    changed = {"intent": dict(INTENT, method="ipw"), "assumptions": []}
    assert "results" not in summary(case.project_root, changed, record)
    assert "bootstrap_replications" not in json.dumps(proposal["changes"])


def test_composed_treatment_checks_complete_cases_without_exposing_observed_levels():
    frame = sample()
    effect = {"capability": "treatment_effects.estimate", "bindings": {
        "treatment": "arm", "outcome": "score", "covariates": ["age"],
        "options": {"method": "aipw", "estimand": "ATT"}}}
    intent = {"design": "compose", "goals": [effect]}
    for invalid, reason in ((frame.assign(arm=frame.arm * 18467), "0 and 1"),
                            (frame.assign(age=frame.age.where(frame.arm == 0)), "0 and 1"),
                            (frame.assign(age=1), "TREATMENT_EFFECTS_COLLINEAR")):
        for design in (intent, INTENT):
            with pytest.raises(OperationValidationError, match=reason) as error:
                compile_intent(design, {}, invalid)
            assert "18467" not in str(error.value), "Keep observed treatment values out of validation messages"
    _, research, _ = compile_intent(intent, {}, frame)
    assert research["input_checks"] == [{"step_id": "goal1", "status": "passed", "code": "OWNER_CHECK_PASSED"}]
    subset = {"capability": "data.subset", "bindings": {"columns": ["age", "arm", "score"]}}
    _, derived, _ = compile_intent({"design": "compose", "goals": [
        subset, {**effect, "from": [1]}]}, {}, frame)
    assert derived["input_checks"][-1]["code"] == "UPSTREAM_SOURCE_PENDING"


def test_direct_workflow_and_intent_check_the_same_sample_once_before_approval(tmp_path, monkeypatch):
    from cProfile import Profile
    from tests.test_agent_plan_preflight import _arguments
    from workbench.engine.packs.treatment_effects import treatment_sample

    frame = sample()
    case = design_fixture(tmp_path, monkeypatch, frame.assign(invalid=frame.arm * 18467))
    step = {"step_id": "estimate", "operation_id": "treatment_effects.estimate", "spec": {
        "input_mode": "frame", "column_bindings": {"treatment": "invalid", "outcome": "score", "covariates": ["age"]},
        "options": {"method": "aipw", "estimand": "ATT"}}}
    blocked = _execute_tool(case, "run_operation", _arguments(case, [step]))
    assert not blocked.ok and "0 and 1" in str(blocked) and "18467" not in str(blocked)
    step["spec"]["column_bindings"]["treatment"] = "arm"
    composed = {"design": "compose", "goals": [{"capability": step["operation_id"], "bindings": {
        **step["spec"]["column_bindings"], "options": step["spec"]["options"]}}]}
    source = {"run_id": case.run_id, "node_ref": "stage:source"}
    for args in (_arguments(case, [step]), {"source": source, "intent": composed}, {"source": source, "intent": INTENT}):
        with Profile() as calls:
            proposal = _execute_tool(case, "run_operation", args)
        assert proposal.ok and proposal.output["requires_confirmation"], proposal
        assert sum(e.callcount for e in calls.getstats() if e.code == treatment_sample.__code__) == 1
    assert not case.orchestrator.operation_store.list_records()


def test_deferred_treatment_failure_names_the_constraint_without_revealing_levels(tmp_path, monkeypatch):
    frame = sample()
    case = design_fixture(tmp_path, monkeypatch, frame.assign(arm=frame.arm * 18467))
    intent = {"design": "compose", "goals": [
        {"capability": "data.subset", "bindings": {"columns": ["score", "arm", "age"]}},
        {"capability": "treatment_effects.estimate", "from": [1], "bindings": {
            "treatment": "arm", "outcome": "score", "covariates": ["age"],
            "options": {"method": "aipw", "estimand": "ATT"}}}]}
    proposed = _execute_tool(case, "run_operation", {
        "source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": intent})
    assert proposed.ok and proposed.output["requires_confirmation"], proposed
    result = confirm(case, proposed)
    assert result.status == "failed" and "0 and 1" in str(result.error)
    assert "18467" not in str(result.error), "Redact observed values on execution as well as preview"


def test_treatment_preflight_uses_bound_complete_cases_and_explicit_estimator():
    frame = sample()
    design = next(item for item in catalog() if item["id"] == INTENT["design"])
    assert set(design["schema"]["required"]) == set(INTENT)
    for field in ("estimand", "method"):
        with pytest.raises(OperationValidationError, match=field):
            compile_intent({k: v for k, v in INTENT.items() if k != field}, {}, frame)
    for change in ({"outcome": "age"}, {"covariates": ["age", "age"]}, {"seed": 33},
                   {"method": "auto"}, {"bootstrap_replications": 99}):
        with pytest.raises(OperationValidationError):
            compile_intent(dict(INTENT, **change), {}, frame)
    for method in ("ipw", "aipw", "ra"):
        steps, research, _ = compile_intent(dict(INTENT, method=method, estimand="ATC"), {}, frame)
        assert steps[0]["spec"]["options"] == {"method": method, "estimand": "ATC"}
        assert ("bootstrap" in str(research["assumptions"]).lower()) == (method == "ra")
    frame.loc[frame.arm == 1, "age"] = None
    with pytest.raises(OperationValidationError, match="0 and 1"):
        compile_intent(INTENT, {}, frame)
    for index in (0, 1):
        frame.loc[frame.index[frame.arm == 1][index], "age"] = index
    with pytest.raises(OperationValidationError, match="TREATMENT_EFFECTS_TOO_FEW_ROWS"):
        compile_intent(INTENT, {}, frame)
