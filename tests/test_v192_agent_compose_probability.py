"""Only the selected, executed contrast appears in a composed report."""
import hashlib
import json

import pytest

from tests.test_agent_plan_preflight import SESSION, fixture
from tests.test_v192_agent_completion_discrete_change import test_manual_discrete_change_and_agent_completion as run_contrast
from workbench.agent.report_sources import collect_report_sources
from workbench.agent.workflow import WorkflowExecutionError
from workbench.artifacts import register_artifact, write_json


def test_composed_probability_change_keeps_its_source_and_execution_commitment(fixture):
    # The fit and its committed contrast exist even when the user's unit is unknown.
    run_contrast(fixture, "收入每增加 1 万元，拥有住房的概率变化多少？", {}, 10, False)
    plan = fixture.orchestrator.plan_store.current(SESSION)
    target = plan.completion["source"]
    ref, = plan.completion_evidence["results"]
    post = {**ref, "role": "diagnostic"}
    model = {"run_id": ref["run_id"], "artifact_id": "logit_1", "role": "primary"}
    def changes(refs):
        return collect_report_sources(fixture.project_root, target, refs)["observed_probability_changes"]

    assert changes([model]) == []
    change, = changes([post, model])
    assert changes([post]) == [change]
    assert (change["source_run_id"], change["source_artifact_id"]) == (ref["run_id"], ref["artifact_id"])
    assert (change["operation"], change["delta"], change["variable"]) == ("discrete_change", 10, "x1")
    assert "execution" not in change and "source" not in change
    root = fixture.project_root / "runs" / ref["run_id"]
    alternate = {**model, "artifact_id": "second_fit"}
    alt_path = root / "model_results/second_fit.json"
    write_json(alt_path, {"model_id": "second_fit", "model_type": "logit", "nobs": change["nobs"],
                          "coefficients": {"x1": {"estimate": 1.4, "std_error": 0.1}}})
    register_artifact(root, "second_fit", alt_path, "model_result", "econometrics", [target["artifact_id"]])
    assert changes([post, alternate]) == []
    index_path = root / "artifacts_index.json"
    index = json.loads(index_path.read_bytes())
    record, = [r for r in index["artifacts"] if r["artifact_id"] == ref["artifact_id"]]
    path = root / record["path"]
    payload = json.loads(path.read_bytes())
    assert (change["estimate"], change["std_error"]) == (payload["result"]["estimate"], payload["result"]["std_error"])
    payload["result"]["estimate"] = 0.99
    path.write_text(json.dumps(payload))
    record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    index_path.write_text(json.dumps(index))
    with pytest.raises(WorkflowExecutionError, match="completed result receipt"):
        changes([post, model])
    assert changes([model]) == []


def test_probability_projection_keeps_the_optional_event_and_excludes_unregistered_fields():
    from workbench.agent.report_sources import _probability_change_scalars
    assert _probability_change_scalars({"outcome_event_label": "续约", "other": "private", "rows": [1]}) == {
        "outcome_event_label": "续约"}
    assert _probability_change_scalars({"outcome_event_label": ["legacy"]}) == {}
    assert _probability_change_scalars({}) == {}
