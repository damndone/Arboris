"""Composition and delivery of probability effects and directions."""
import hashlib
import json
import pytest
from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from tests.test_v192_agent_completion_discrete_change import (
    test_manual_discrete_change_and_agent_completion as run_contrast,
)
from workbench.agent.completion import partial_notice
from workbench.agent.numeric_grounding import check
from workbench.agent.report_sources import collect_report_sources
from workbench.agent.workflow import WorkflowExecutionError
from workbench.artifacts import register_artifact, write_json
from workbench.agent.playbook_chains import expand_workflow_playbook
from workbench.contracts.common.errors import OperationValidationError


def test_composed_probability_change_keeps_its_source_and_execution_commitment(fixture):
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


QUESTION = "收入每增加 1 万元，拥有住房的概率变化多少？"


@pytest.mark.parametrize("question,labels,delta,clarify", [
    (QUESTION, {}, 10, True),
    (QUESTION, {"x1": "收入", "yb": "拥有住房"}, 10, True),
    (QUESTION, {"x1": "价格（千元）", "yb": "拥有住房"}, 10, False),
    (QUESTION, {"x1": "收入（千元）", "yb": "失业"}, 10, False),
    (QUESTION, {"x1": "收入（美元）", "yb": "拥有住房"}, 10, False),
    (QUESTION, {"x1": "收入（千元）", "yb": "拥有住房"}, 1, False),
    (QUESTION, {}, -10, False),
    (QUESTION, {}, 3, False),
    ("How much does the probability of yb change for a 3-unit increase in x2?", {}, 3, False),
])
def test_only_unresolved_column_meanings_prompt_for_clarification(fixture, question, labels, delta, clarify):
    run_contrast(fixture, question, labels, delta, False)
    check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert check["status"] == "partial"
    assert check["missing"] == ["question:requested_probability_change"]
    notice = partial_notice(check, "zh")
    assert ("probability_change_clarification" in check) == clarify
    if clarify:
        assert "x1" in notice and "原始单位" in notice
        assert "回复「继续」" not in notice and "把回答对应" not in notice
        assert "confirm" in check["next_step"].lower()
        assert "continue" not in partial_notice(check, "en").lower()


def test_clarification_requires_an_executed_contrast_of_the_right_source_scale_and_sample(fixture):
    from dataclasses import replace
    from workbench.agent.completion import _Products
    from workbench.agent.completion_probability import missing_change
    from tests.test_agent_plan_preflight import SESSION

    run_contrast(fixture, QUESTION, {}, 10, False)
    plan = fixture.orchestrator.plan_store.current(SESSION)
    products = _Products(fixture.project_root)
    evidence = plan.completion_evidence
    def check(contract, refs):
        gap, clarification = missing_change(plan.task_requirements, contract, refs, products)
        assert gap and clarification is None

    check(plan.completion, {"results": []})
    check({**plan.completion, "source": {**plan.completion["source"], "sha256": "0" * 64}}, evidence)
    [ref] = evidence["results"]
    artifact = products.load(ref)
    for field, value in [("scale", "link"), ("nobs", 1), ("at", "mean"), ("operation", "margins")]:
        result = {**artifact.payload["result"], field: value}
        products.cache[ref["run_id"], ref["artifact_id"]] = replace(
            artifact, payload={**artifact.payload, "result": result})
        check(plan.completion, evidence)


def _messages(estimate):
    result = {"operation": "discrete_change", "scale": "response_probability",
              "outcome_event_label": "renewal", "outcome": "续约", "estimate": estimate, "std_error": 0.012}
    product = {"operation_id": "postestimation.discrete_change", "artifact_type": "post_estimation",
               "artifact_id": "effect", "run_id": "fitted", "result": result}
    receipt = {"status": "completed", "outputs": {"post_estimation_results": [product]}}
    return [{"role": "user", "content": "Estimate the change."},
            {"role": "system", "name": "workbench", "content": json.dumps(receipt)}]


def test_direction_applies_to_the_named_probability_effect_at_its_written_precision():
    messages = _messages(-0.02476)
    assert not check("平均预测续约概率下降 2.48 个百分点，标准误为 1.2 个百分点。", messages)
    assert not check("The probability of renewal decreased by 2.48 percentage points.", messages)
    assert check("Renewal probability increased by 2.48 percentage points.", messages)
    positive = _messages(0.02476)
    finding, = check("平均预测续约概率下降 2.48 个百分点。", positive)
    assert finding.closest == ("+2.48 pp",)
    assert check("续约概率下降了约 2.48 个百分点。", positive)
    assert check("The probability of renewal decreased by approximately 2.48 percentage points.", positive)
    assert not check("续约概率下降了约 2.48 个百分点。", messages)
    assert not check("续约概率提高 2.48 个百分点，标准误 1.2。", positive)
    assert check("续约概率提高 1.2 个百分点。", positive)
    assert not check("未续约概率下降 2.48 个百分点。", positive)
    assert not check("Renewal probability increased by 2.48 percentage points (SE 1.2).", positive)
    finding, = check("Renewal probability increased by 2.48 percentage points (SE 1.2).", messages + [
        {"role": "user", "content": "An unrelated question about 2.48 and 1.2."}])
    assert finding.status == "INSUFFICIENT_EVIDENCE" and not finding.closest, (
        "Unrelated numbers in a new prompt cannot certify the previous effect or inherit its direction")


def test_sign_follows_the_permitted_public_artifact_after_journal_projection(tmp_path):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.operation_outcome import outcome_text
    from workbench.agent.prefetch_design import correction_evidence
    from workbench.agent.session import JsonlSessionRepository
    from workbench.egress import EgressPolicy, save_policy
    from workbench.llm.config import LLMConfig

    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("s", chain_id="c", role="chain")
    question, internal = _messages(0.02476)
    receipt = json.loads(internal["content"])
    product, = receipt["outputs"]["post_estimation_results"]
    ref = {"operation_record_id": "rec", "artifact_id": "effect", "artifact_type": "post_estimation"}
    artifact = {"artifact_id": "effect", "artifact_type": "post_estimation", "evidence_ref": ref,
                "result": product["result"]}
    step = {"step_id": "change", "operation_id": product["operation_id"], "status": "completed",
            "read_with": {"operation_record_id": "rec"}, "artifacts": [artifact]}
    facts = {"operation_record_id": "rec", "status": "completed", "results": [step]}
    repo.append("s", "message", question)
    repo.append("s", "custom_message", {"message_type": "operation_result", "operation_result": receipt,
                                         "content": internal["content"]})
    repo.append("s", "custom_message", {"message_type": "agent_operation_result", "metadata": facts,
                "name": "workbench_operation_result", "content": outcome_text(facts)})
    messages = ContextBuilder(repo).build("s").messages
    config = LLMConfig("https://model.invalid/v1", "offline", "mock", provider_id="reader")
    visible = correction_evidence(messages, project=tmp_path, config=config, can_read=True)
    assert json.dumps(visible).count("0.02476") == 1
    wrong = "续约概率下降 2.48 个百分点。"
    assert check(wrong, visible), "Check the signed change on the confirmed result, not only on the local journal"
    assert not check("续约概率提高 2.48 个百分点。", visible)
    def assert_no_signed_evidence(context):
        finding, = check(wrong, context)
        assert finding.status == "INSUFFICIENT_EVIDENCE" and not finding.closest, (
            "Require current evidence without attributing a direction to stale or unowned numbers")

    assert_no_signed_evidence(visible + [question])
    assert_no_signed_evidence([{**question, "content": messages[-1]["content"]}])
    output = {"operation": {"record_id": "rec", "status": "completed"}, "executed": True, "results": [step]}
    tool = {"role": "tool", "name": "run_operation", "content": json.dumps({"ok": True, "output": output})}
    assert check(wrong, [question, tool]) and check(wrong, visible + [tool])
    artifact["evidence_ref"] = {**ref, "operation_record_id": "another"}
    assert_no_signed_evidence([question, {**tool, "content": json.dumps({"ok": True, "output": output})}])
    artifact["evidence_ref"] = ref
    step["artifacts"].append({**artifact, "artifact_id": "other", "evidence_ref": {**ref, "artifact_id": "other"}})
    assert_no_signed_evidence([question, {**tool, "content": json.dumps({"ok": True, "output": output})}])
    save_policy(tmp_path, EgressPolicy(providers={"reader": frozenset({"workbench_state"})}))
    assert "0.02476" not in str(correction_evidence(messages, project=tmp_path, config=config, can_read=True))


def test_exhausted_numeric_repair_marks_the_final_question_partial():
    from workbench.agent.completion_status import decide

    payload = {"content": "See the unverified numbers.", "stop_reason": "stop",
               "completion_check": {"scope": "question", "status": "requirements_met", "missing": [],
                                    "playbook_status": "requirements_met"},
               "numeric_check": {"unverified": [{"text": "decreased by 2.48"}]}}
    decide(payload, "en")
    assert payload["analysis_completion"]["status"] == "partial"
    assert payload["completion_check"]["missing"] == ["question:answer_numbers_unverified"]
    assert payload["completion_check"]["status"] == "partial"
    assert payload["completion_check"]["playbook_status"] == "requirements_met"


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
        assert ("a report.compose step that requires it" in json.dumps(calls[0])) == shorthand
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
