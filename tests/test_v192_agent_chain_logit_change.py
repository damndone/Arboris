import json

import pytest

from workbench.agent.playbook_chains import expand_workflow_playbook
from workbench.contracts.common.errors import OperationValidationError


def test_existing_logit_uses_verified_signed_change_and_selected_model():
    args = {"target": {"run_id": "run", "node_ref": "stage:cleaned"},
            "changes": {"playbook": {"id": "logit_change_report", "model_ref": "model:existing",
                                     "variable": "dose", "delta": -2.5}}}
    source = {**args["target"], "artifact_id": "cleaned", "sha256": "a" * 64}
    facts = {"model": {"model_type": "logit", "node_ref": "model:existing", "outcome": "improved",
                       "predictors": ["dose"]}, "source": source,
             "probability_change": {"dose": {"improved": {"delta": "-2.5"}}}}
    packet = json.dumps({"context": {"observations": facts}})
    steps = expand_workflow_playbook(args, packet=packet)["changes"]["steps"]
    assert [s["operation_id"] for s in steps] == ["postestimation.discrete_change", "report.compose"]
    assert steps[0]["spec"] == {"at": "observed_average", "delta": -2.5,
                                "model_ref": "model:existing", "variable": "dose"}
    assert steps[1]["depends_on"] == steps[1]["spec"]["required_steps"] == [steps[0]["step_id"]]
    assert steps[1]["spec"]["result_refs"] == [{"run_id": "run", "artifact_id": "existing", "role": "primary"}]
    for key, value in (("delta", 2.5), ("model_ref", "model:other"), ("variable", "other")):
        changed = {**args["changes"]["playbook"], key: value}
        with pytest.raises(OperationValidationError):
            expand_workflow_playbook({**args, "changes": {"playbook": changed}}, packet=packet)
    with pytest.raises(OperationValidationError):
        expand_workflow_playbook(args)


@pytest.mark.parametrize("shorthand", [False, True])
def test_ask_approved_existing_fit_publishes_its_own_comparison(tmp_path, shorthand):
    import asyncio
    from dataclasses import replace
    from pathlib import Path

    from fastapi.testclient import TestClient
    from tests.test_agent_routes import _config
    from workbench.agent.context_tools import NodeOperationContextProvider, InspectNodeContextRequest
    from workbench.agent.model import ModelStreamEvent
    from workbench.agent.operations import OperationRecordStore
    from workbench.agent.report_sources import collect_report_sources
    from workbench.agent.runtime_adapter import headless_runtime_scope
    from workbench.agent.workflow import WorkflowExecutionError, WorkflowStateStore
    from workbench.app import app
    from workbench.cli_agent import run_headless
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    root = create_project(tmp_path, "cohort").root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"], mode="auto",
                       model_type="logit", y="yb", x=["x1", "x2", "x3"],
                       labels={"variable_labels": {"x1": "收入（千元）", "yb": "拥有住房"},
                               "value_labels": {"yb": {"0": "无住房", "1": "拥有住房"}}})
    run = fit["run_id"]
    target = {"run_id": run, "node_ref": "stage:cleaned"}
    ctx = NodeOperationContextProvider(root).inspect_node_context(InspectNodeContextRequest(
        request_id="source", owner_run_id=run, op_node_id="stage:cleaned", active_head_run_id=run))
    choice = {"id": "logit_change_report", "model_ref": "model:logit_1", "variable": "x1", "delta": 10}
    steps = [{"step_id": "comparison", "operation_id": "postestimation.discrete_change",
              "spec": {k: choice[k] for k in ("model_ref", "variable", "delta")}},
             {"step_id": "report", "operation_id": "report.compose", "depends_on": ["comparison"],
              "spec": {"required_steps": ["comparison"]}}]
    args = {"operation_id": "operation.multi_step", "target": target,
            "preconditions": {k: ctx[k] for k in ("active_head_run_id", "context_fingerprint",
                                                  "context_version", "owner_resolution")},
            "changes": {"playbook": choice} if shorthand else {"steps": steps},
            "evidence_refs": [], "expected_effect": [], "risks": []}
    calls = []

    class Select:
        async def stream(self, request):
            from workbench.agent.model import provider_request_parts
            wire, _ = provider_request_parts(request, reasoning_source=None)
            calls.append(wire)
            if len(calls) == 1:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": "select", "tool_id": "run_operation", "arguments": args})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Done")
                yield ModelStreamEvent.done(request.request_id)

    params = {"project_root": str(root)}
    # The explicit case has all formal parameters despite having no natural-language contrast prefetch.
    question = "请说明收入每增加 1 万元，拥有住房的概率变化多少。" if shorthand else "Run my selected steps."
    with headless_runtime_scope(adapter_factory=lambda _: Select(), config=_config()), TestClient(app) as client:
        init = client.post("/agent/sessions", params=params, json={"role": "chain", "chain_id": f"run:{run}",
            "run_id": run, "focus": {"kind": "node", "id": "model:logit_1", "run_id": run, "label": "Logit"},
            "context_packet": {}})
        assert init.status_code == 200
        session = init.json()["session_id"]
        turn = asyncio.run(run_headless(root, question, session_id=session, mode="ask",
                                       execution_policy="proposal_only", on_event=lambda _: None))
        proposal, = turn["pending_proposals"]
        assert len(calls) == 1 and len(proposal["changes"]["steps"]) == 2
        assert ("logit_change_report" in json.dumps(calls[0])) == shorthand
        records = OperationRecordStore(root / "workbench")
        assert not records.list_records()
        approved = client.post(f"/agent/sessions/{session}/proposals/{proposal['proposal_id']}/confirm",
                               params=params, json={**{k: proposal[k] for k in ("revision", "fingerprint")},
                                                    "active_head_run_id": run})
        assert approved.status_code == 200, approved.text
    parent, = [r for r in records.list_records() if r.proposal_id == proposal["proposal_id"]]
    assert parent.status == "completed", parent.error
    run_root = root / "runs" / run
    state = parent.outputs["workflow_state"]
    comparison, = state["steps"]["comparison"]["artifact_ids"]
    artifacts = {r["artifact_id"]: run_root / r["path"]
                 for r in json.loads((run_root / "artifacts_index.json").read_bytes())["artifacts"]}
    result = json.loads(artifacts[comparison].read_bytes())["result"]
    report = next(artifacts[a] for a in state["steps"]["report"]["artifact_ids"] if a.endswith("_html"))
    table = report.read_text().split('id="observed-probability-changes"', 1)[1].split("</table>", 1)[0]
    assert all(label in table for label in ("拥有住房", "yb = 1", "x1", str(result["nobs"]),
                                           f'{100 * result["estimate"]:+.4g}', f'{100 * result["std_error"]:.4g}'))

    store = WorkflowStateStore(root, state["workflow_id"])
    unfinished = replace(store.current(), status="running")
    store.append(unfinished)
    ref = {"run_id": run, "artifact_id": comparison, "role": "diagnostic"}
    source = {**target, "artifact_id": "cleaned_dataset"}
    with pytest.raises(WorkflowExecutionError, match="completed result receipt"):
        collect_report_sources(root, source, [ref])
    forged = {(run, comparison): ("another_workflow", state["plan_fingerprint"], "comparison",
                                  state["steps"]["comparison"]["result_fingerprint"])}
    with pytest.raises(WorkflowExecutionError, match="completed result receipt"):
        collect_report_sources(root, source, [ref], active_dependencies=forged)
    valid = {(run, comparison): (state["workflow_id"], state["plan_fingerprint"], "comparison",
                                 state["steps"]["comparison"]["result_fingerprint"])}
    altered = replace(unfinished.steps["comparison"], fingerprint="c" * 64)
    store.append(replace(unfinished, steps={**unfinished.steps, "comparison": altered}))
    with pytest.raises(WorkflowExecutionError, match="completed result receipt"):
        collect_report_sources(root, source, [ref], active_dependencies=valid)
    # Even a locally re-indexed payload and matching step receipt cannot replace its dataset.
    import hashlib
    comparison_path = artifacts[comparison]
    wrapper = json.loads(comparison_path.read_bytes())
    wrapper["source"]["sha256"] = "d" * 64
    comparison_path.write_text(json.dumps(wrapper))
    digest = hashlib.sha256(comparison_path.read_bytes()).hexdigest()
    index_path = run_root / "artifacts_index.json"
    index = json.loads(index_path.read_bytes())
    next(row for row in index["artifacts"] if row["artifact_id"] == comparison)["sha256"] = digest
    index_path.write_text(json.dumps(index))
    altered = replace(unfinished.steps["comparison"], result_fingerprint=digest)
    store.append(replace(unfinished, steps={**unfinished.steps, "comparison": altered}))
    valid[(run, comparison)] = (state["workflow_id"], state["plan_fingerprint"], "comparison", digest)
    with pytest.raises(WorkflowExecutionError, match="completed result receipt"):
        collect_report_sources(root, source, [ref], active_dependencies=valid)


@pytest.mark.parametrize("variable", [["dose"], {"name": "dose"}])
def test_existing_logit_rejects_non_string_predictor(variable):
    args = {"target": {"run_id": "run", "node_ref": "stage:cleaned"},
            "changes": {"playbook": {"id": "logit_change_report", "model_ref": "model:existing",
                                     "variable": variable, "delta": 1}}}
    observations = {"model": {"node_ref": "model:existing", "model_type": "logit", "predictors": ["dose"]},
                    "source": args["target"]}
    with pytest.raises(OperationValidationError, match="predictor"):
        expand_workflow_playbook(args, packet=json.dumps({"context": {"observations": observations}}))


@pytest.mark.parametrize("reference", [{}, {"distribution": "z"}, {"distribution": "t", "df": 12}])
def test_report_projects_only_registered_probability_interval_scalars(reference):
    from workbench.agent.report_sources import _probability_change_scalars

    registered = {"estimate": .02, "std_error": .01}
    if reference:
        registered.update(ci_lower=-.003, ci_upper=.043, level=.95, interval_method="pointwise_delta_wald", **reference)
    assert _probability_change_scalars({**registered, "rows": [1, 2, 3]}) == registered
