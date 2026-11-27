"""Three recorded Ask update_plan divergences against fresh fitted products."""

from copy import deepcopy
import re

import pandas as pd
import pytest

from tests.test_agent_completion_outcome_real_fits import _execute
from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from workbench.agent.completion import source_receipt
from workbench.orchestrator import run_workflow


# These artifact identities belonged to the historical workflows. The other
# results in each update keep their registered identities throughout the test.
@pytest.mark.parametrize("scope,margin_ids,prefix_count", [
    pytest.param("question", ["workflow_postestimation_margins_e1bbfefa55fe9014_ef881d787c788ec4ba4b235f"],
                 0, id="binary_logit.goal.r1-tool10"),
    pytest.param("analysis", ["workflow_postestimation_margins_82daadc014b6c108_513fbe22cba208aa87165711",
                              "workflow_postestimation_margins_d36a82ae12f066d1_35a73d0637fa00919ccb5d99"],
                 0, id="binary_logit.open.r2-tool21"),
    pytest.param("analysis", ["workflow_postestimation_margins_da9ab71d9e3ae603_a89fbe8dab79ffd9fe8d719f"],
                 3, id="binary_logit.open.r3-tool11"),
])
def test_recorded_update_plan_only_accepts_registered_source_bound_results(fixture, scope, margin_ids, prefix_count):
    root = fixture.project_root
    source = root / "binary.csv"
    frame = pd.read_csv(root / "runs" / fixture.run_id / "data.csv")
    frame.rename(columns={"event": "owns_home", "wage": "income_k", "period": "age"})[
        ["owns_home", "income_k", "age"]].to_csv(source, index=False)

    def fit(family):
        run = run_workflow(root, [source], mode="auto", model_type=family, y="owns_home", x=["income_k", "age"])
        assert run["status"] == "completed"
        return run["run_id"]

    parent = fit("ols")
    contract = {"scope": scope, "playbooks": ["outcome_family"] if scope == "analysis" else [],
                "source": source_receipt(root, {"run_id": parent, "artifact_id": "cleaned_dataset"})}
    models = []
    margins = []
    for family in ("logit", "probit")[:len(margin_ids)]:
        owner = fit(family)
        model = {"run_id": owner, "artifact_id": f"{family}_1"}
        models.append(model)
        state = _execute(root, contract, f"current-{family}", [
            {"step_id": "margins", "operation_id": "postestimation.margins",
             "spec": {"model_run_id": owner, "model_ref": f"model:{family}_1", "variables": ["income_k"]}}])
        artifact_id, = state.steps["margins"].artifact_ids
        margins.append({"run_id": parent, "artifact_id": artifact_id})

    exploration = []
    if scope == "analysis":
        for col in ("owns_home", "income_k", "age"):
            state = _execute(root, contract, f"explore-{col}", [
                {"step_id": "describe", "operation_id": "statistical.explore",
                 "spec": {"operation": "summarize_detail", "selected_columns": [col]}}])
            artifact_id, = [name for name in state.steps["describe"].artifact_ids
                            if re.fullmatch(r"statistical_exploration_[a-f0-9]+", name)]
            exploration.append({"run_id": parent, "artifact_id": artifact_id})

    current = {"results": exploration[:prefix_count] + margins + exploration[prefix_count:]}
    if scope == "analysis":
        current["models"] = [models[0]]
    historical = deepcopy(current)
    expected_fields = []
    if scope == "analysis":
        historical["models"][0]["run_id"] = parent
        expected_fields.append("models[0]")
    for index, artifact_id in enumerate(margin_ids, start=prefix_count):
        historical["results"][index]["artifact_id"] = artifact_id
        expected_fields.append(f"results[{index}]")

    args = {"question": "Estimate how income relates to home ownership.", "criteria": ["Use registered estimates"],
            "steps": [{"step_id": "explain", "title": "Explain the marginal effects",
                       "operation_ids": ["postestimation.margins"]}], "completion": contract}
    before = _execute_tool(fixture, "update_plan", args)
    assert before.ok and before.output["saved"]
    store = fixture.orchestrator.plan_store
    original = store.current(SESSION)
    denied = _execute_tool(fixture, "update_plan", {**args, "completion_evidence": historical})
    assert denied.ok and denied.output["saved"] is False
    assert denied.output["error_code"] == "COMPLETION_EVIDENCE_UNRESOLVED"
    assert re.findall(r"(?:models|results)\[\d+\]", denied.output["error"]) == expected_fields
    assert store.current(SESSION) == original
    saved = _execute_tool(fixture, "update_plan", {**args, "completion_evidence": current})
    assert saved.ok and saved.output["saved"], saved
    assert store.current(SESSION).completion_evidence == current
