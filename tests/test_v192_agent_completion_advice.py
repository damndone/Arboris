"""Reconcile delivered advice only with the selected, registered primary result."""
import asyncio

import pytest

from tests.test_agent_completion_request_refs import analysis, inspect
from tests.test_agent_completion_outcome_real_fits import fits
from tests.test_agent_plan_preflight import fixture
from tests.test_v192_agent_completion_controller import SESSION, attach, report_count, report_due
from workbench import analysis_ledger
from workbench.canonical import sha256_canonical
from workbench.design_advisor import advise_design


def receipt(case, kind, outcome="rent"):
    facts = {"source": {**case.contract["source"], "node_ref": "stage:cleaned"},
             "dataset": {"row_count": 80, "columns": [{"name": outcome, "unique_count": 2}]},
             "design": {"outcome_type": kind}, "model": {"outcome": outcome}}
    advice = advise_design(facts)
    return {"advice": advice, "advice_sha256": sha256_canonical(advice), "request_id": "dispatch-1"}


def delivered(case, packet):
    case.repository.append(SESSION, "design_advice_delivered", packet or {
        "request_id": "next-request", "advice_sha256": None, "advice": None})


def update(case, reason):
    return asyncio.run(case.orchestrator.tool_registry("chain-a").execute({
        "tool_call_id": "why", "tool_id": "update_plan",
        "arguments": {"completion_evidence": {"method_choice_reasons": [reason]}}},
        session_id=SESSION, metadata={"command_id": "why", "provider_step": 1,
                                      "tool_call_id": "why", "invocation_id": "why"}))


def test_legacy_primary_override_without_prefit_reason_is_logged_once(report_due):
    case = report_due
    packet = receipt(case, "binary")
    delivered(case, packet)
    before = report_count(case)
    checked = inspect(case, invocation="method-inspection")
    [choice] = checked["method_choices"]
    assert choice["status"] == "reason_required" and choice["family"] == "ols_robust"
    assert checked["status"] == "partial" and "method_choice:override_reason" in checked["missing"]
    from workbench.agent.completion import partial_notice
    assert "缺少拟合前记录的选择理由" in partial_notice(checked, "zh")
    assert "without a verified pre-fit reason" in partial_notice(checked, "en")
    assert choice["primary"]["run_id"] == case.run_id
    assert choice["outcome"] == "rent" and choice["candidate_families"] == ["logit", "probit"]
    saved = update(case, {"reason": "This was learned after the fit."})
    assert not saved.ok
    core = attach(case, "The fitted results are available.")
    basis = case.orchestrator._completion_check(SESSION)["verified_manifest_sha256"]
    for attempt in range(2):
        if attempt:
            delivered(case, {**packet, "request_id": "same-advice-resent"})
        checked = case.orchestrator._completion_check(SESSION)
        assert checked["verified_manifest_sha256"] == basis
        core._user_text = "Continue the analysis"
        payload = {"content": "The results are ready.", "stop_reason": "stop", "completion_check": checked}
        core._prepare_completion_candidate(payload, model_text=payload["content"])
        assert not payload["analysis_completion"]["server_marker"]
    entries = [row for row in analysis_ledger.read(case.project) if row.get("event_type") == "method_choice"]
    assert [row["method_choice"] for row in entries] == [choice]
    assert entries[0]["steps"] == [] and report_count(case) == before


@pytest.mark.parametrize("fault", ["different_outcome", "different_source", "altered_advice", "unoffered"])
def test_unrelated_or_undelivered_advice_cannot_require_or_credit_a_choice(report_due, fault):
    case = report_due
    packet = receipt(case, "binary", outcome="density" if fault == "different_outcome" else "rent")
    if fault == "different_source":
        packet["advice"]["source"]["run_id"] = "other"
        packet["advice_sha256"] = sha256_canonical(packet["advice"])
    if fault == "altered_advice":
        packet["advice_sha256"] = "0"*64
    delivered(case, None if fault == "unoffered" else packet)
    check = inspect(case, invocation="method-inspection")
    assert not check.get("method_choices") and "method_choice:override_reason" not in check["missing"]


def test_two_high_risk_fits_bind_their_own_prefit_reasons_and_confirmed_parameters(analysis):
    from copy import deepcopy
    from dataclasses import replace
    from tests.test_agent_operation_request_refs import refs
    from workbench.agent.delivery import delivery_check

    case = analysis
    offered = inspect(case, invocation="prepare-operation")["operation_requests"][0]
    args = refs().read(case.repository, session_id=SESSION, request_ref=offered["request_ref"])["arguments"]
    packet = receipt(case, "binary")
    delivered(case, packet)
    reason = "Estimate the change in mean rent per unit of density on the original scale."
    comparison_reason = "Report the linear probability scale beside the primary fit."
    steps = [{"step_id": step, "operation_id": "model.genesis", "spec": {"model_family": "ols",
              "branches": [{"branch_id": "main", "outcome": "rent", "predictors": ["density"]}]}}
             for step in ("primary", "comparison")]
    args = {**args, "evidence_refs": [], "risks": [], "expected_effect": [], "changes": {"steps": steps}, "method_choice_reasons": [
        {"step_id": "primary", "branch_id": "main", "reason": reason}]}
    def run(arguments):
        return asyncio.run(case.orchestrator.tool_registry("chain-a").execute(
            {"tool_call_id": "fit", "tool_id": "run_operation", "arguments": arguments}, session_id=SESSION))
    invalid = run({**args, "method_choice_reasons": [{"step_id": "wrong", "branch_id": "main", "reason": reason}]})
    assert not invalid.ok
    unexplained = run(args)
    assert not unexplained.ok and unexplained.error == "OperationValidationError"
    assert "step_id comparison, branch_id main" in str(unexplained.error_details)
    assert "step_id primary" not in str(unexplained.error_details)
    args["method_choice_reasons"].append({"step_id": "comparison", "branch_id": "main", "reason": comparison_reason})
    offered = run(args)
    assert offered.ok and offered.output["requires_confirmation"], offered
    assert report_count(case) == 0
    proposal = case.orchestrator.proposal_store.latest_revision(offered.output["proposal"]["proposal_id"])
    assert proposal.has_valid_fingerprint() and proposal.changes == {"steps": steps}
    for index in (0, 1):
        changed = deepcopy(proposal.changes)
        changed["steps"][index]["spec"]["branches"][0]["outcome"] = "density"
        assert not replace(proposal, changes=changed).has_valid_fingerprint()
    record = asyncio.run(case.runner(proposal, "user"))
    assert record.status == "completed", record.error
    states = record.outputs["workflow_state"]["steps"]
    plan = case.orchestrator._bound_plan(SESSION)
    for step, expected_reason in (("comparison", comparison_reason), ("primary", reason)):
        [branch] = states[step]["model_branches"]
        ref = {"run_id": branch["run_id"], "artifact_id": branch["model_id"]}
        other = states["comparison" if step == "primary" else "primary"]["model_branches"][0]
        selected = replace(plan, completion_evidence={"models": [ref], "sensitivity": [
            {"run_id": other["run_id"], "artifact_id": other["model_id"]}]})
        check = delivery_check(case.project, selected, session_id=SESSION)
        [choice] = check["method_choices"]
        assert choice["status"] == "override", choice
        assert choice["primary"]["run_id"] == ref["run_id"]
        assert choice["reason"] == expected_reason and choice["operation_record_id"] == record.record_id
        assert choice["fingerprint"] == proposal.fingerprint and choice["step_id"] == step
        if step == "primary":
            case.orchestrator.plan_store.update(SESSION, lambda active: replace(active, completion_evidence=selected.completion_evidence))
            core = attach(case, "Only the prespecified primary fit is used.")
            core._user_text = "Continue the analysis"
            payload = {"content": "The fit is available.", "stop_reason": "stop", "completion_check": core.completion_check()}
            core._prepare_completion_candidate(payload, model_text=payload["content"])
            logged = [row["method_choice"] for row in analysis_ledger.read(case.project) if row.get("event_type") == "method_choice"]
            assert logged == [choice]
    for current in (receipt(case, "continuous"), None):
        delivered(case, current)
        checked = delivery_check(case.project, selected, session_id=SESSION)
        assert "method_choices" not in checked and reason not in str(checked)


def test_agreeing_primary_preserves_family_variant_without_a_reason(report_due):
    case = report_due
    delivered(case, receipt(case, "continuous"))
    checked = inspect(case, invocation="method-inspection")
    [choice] = checked["method_choices"]
    assert choice["family"] == "ols_robust" and choice["status"] == "recommended"
    assert choice["reason"] is None and choice["candidate_families"] == ["ols"]
    assert choice["primary"]["run_id"] == case.run_id
    assert checked["missing"] == ["report:registered_nonempty"]


def test_binary_link_outcome_comes_from_its_own_registered_fit(fixture):
    from types import SimpleNamespace
    from tests.test_agent_plan_preflight import _arguments, _execute_tool
    from workbench.agent.completion import source_receipt
    from workbench.agent.delivery import delivery_check
    from workbench.agent.plans import Plan
    from workbench.lineage.run_inputs import write_run_inputs
    from workbench.lineage.upload_store import store_upload_bytes

    root = fixture.project_root
    run = root / "runs" / fixture.run_id
    sha = store_upload_bytes(root, (run / "data.csv").read_bytes(), filename="survey.csv")
    write_run_inputs(run, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": sha, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    args = _arguments(fixture, [])
    args["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    offered = _execute_tool(fixture, "run_operation", args)
    proposal = fixture.orchestrator.proposal_store.latest_revision(offered.output["proposal"]["proposal_id"])
    context = {"current_active_head_run_id": fixture.run_id,
               "current_context_fingerprint": proposal.preconditions["context_fingerprint"]}
    accepted = fixture.orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
        fingerprint=proposal.fingerprint, actor_type="user", **context)
    fitted = asyncio.run(fixture.orchestrator.execute_confirmed_operation(accepted.record_id, project_root=root, **context))
    assert fitted.status == "completed", fitted.error
    states = fitted.outputs["workflow_state"]["steps"]
    def ref(step):
        [branch] = states[step]["model_branches"]
        return {"run_id": branch["run_id"], "artifact_id": branch["model_id"]}
    contract = {"source": source_receipt(root, args["target"]), "playbooks": ["outcome_family"]}
    case = SimpleNamespace(contract=contract, repository=fixture.repository)
    packet = receipt(case, "binary", outcome="event")
    packet["advice"]["source"]["node_ref"] = "stage:source"
    packet["advice_sha256"] = sha256_canonical(packet["advice"])
    delivered(case, packet)
    plan = Plan("p", 1, "draft", "Compare event probabilities.", (), (), (),
                completion=contract, completion_evidence={"models": [ref("primary")], "sensitivity": [ref("sensitivity")]})
    checked = delivery_check(root, plan, session_id=SESSION)
    [choice] = checked["method_choices"]
    assert choice["status"] == "recommended" and choice["family"] == "logit" and choice["outcome"] == "event"
    assert choice["primary"]["run_id"] == ref("primary")["run_id"]


def test_offline_http_delivered_advice_reconciles_the_real_seed_primary(tmp_path, monkeypatch):
    from tests import test_v192_agent_prefetch as transport
    from tests.test_agent_completion_sensitivity import _fit, _leverage_frame
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.delivery import delivery_check
    from workbench.agent.plans import Plan

    project, run_id, contract = _fit(tmp_path, _leverage_frame())
    monkeypatch.setattr(transport, "RUN_ID", run_id)
    orch, _, send = transport.chain((NodeOperationContextProvider(project), project / "runs" / run_id), monkeypatch)
    question = "Fit a model for rent using density and report a sensitivity analysis."
    [facts] = transport.initial_packets(send(question))
    candidates = [item["family"] for item in facts["design_advice"]["candidates"]]
    assert "ols" in candidates
    plan = Plan("p", 1, "draft", question, (), (), (), completion=contract)
    checked = delivery_check(project, plan, session_id="session")
    [choice] = checked["method_choices"]
    assert choice["candidate_families"] == candidates
    assert choice["status"] == "recommended" and choice["outcome"] == "rent"
    assert choice["primary"]["run_id"] == run_id and choice["family"] == "ols_robust"
    [delivery] = [e.payload for e in orch.repository.get_branch("session") if e.entry_type == "design_advice_delivered"]
    assert choice["request_id"] == delivery["request_id"] and choice["advice_sha256"] == delivery["advice_sha256"]


def test_confirmed_rerun_binds_child_witness_and_source_dataset_to_its_prior_reason(analysis, tmp_path):
    import json
    import time
    from dataclasses import replace
    from workbench.agent.delivery import delivery_check
    from workbench.lineage.run_inputs import write_run_inputs
    from workbench.lineage.upload_store import store_upload_bytes
    from workbench.lineage.node_write_validation import NodeWriteOperationRequestV1, compute_context_fingerprint

    case = analysis
    root = case.project
    run = root / "runs" / case.run_id
    source_file = tmp_path / "leverage.csv"
    digest = store_upload_bytes(root, source_file.read_bytes(), filename=source_file.name)
    write_run_inputs(run, form={"mode": "auto", "model_type": "ols", "y": "rent", "x": "density", "covariance": "robust"},
                     upload={"sha256": digest, "filename": source_file.name}, rerun_of=None, from_node=None,
                     rerun_reason="initial", override_hash=None, dag_hash="source")
    index = json.loads((run / "node_index.json").read_text())
    node = next(key for key in index if key.startswith("model:"))
    node_hash = index[node]["node_hash"]
    context = NodeWriteOperationRequestV1(request_id="rerun", operation="rerun", context_version="node-operation-context/v1",
        context_fingerprint="pending", owner_run_id=case.run_id, op_node_id=node, node_hash=node_hash,
        forest_node_key=node_hash, owner_resolution="active_head_contains_node", active_head_run_id=case.run_id)
    fp = compute_context_fingerprint(root / "runs", context)
    delivered(case, receipt(case, "binary"))
    reason = "Estimate the mean change in rent on its original scale."
    args = {"operation_id": "model.rerun", "target": {"run_id": case.run_id, "node_ref": node,
            "node_hash": node_hash, "forest_node_key": node_hash}, "preconditions": {"context_version": context.context_version,
            "context_fingerprint": fp, "active_head_run_id": case.run_id, "owner_resolution": context.owner_resolution},
            "changes": {"covariance": {"old": "robust", "new": "unadjusted"}}, "method_choice_reasons": [{"reason": reason}],
            "evidence_refs": [], "expected_effect": [], "risks": []}
    orch = case.orchestrator
    offered = asyncio.run(orch.tool_registry("chain-a").execute(
        {"tool_call_id": "rerun", "tool_id": "run_operation", "arguments": args}, session_id=SESSION))
    assert offered.ok and offered.output["requires_confirmation"], offered
    p = orch.proposal_store.latest_revision(offered.output["proposal"]["proposal_id"])
    context = {"current_context_fingerprint": fp, "current_active_head_run_id": case.run_id}
    record = orch.confirm_proposal(p.proposal_id, revision=p.revision, fingerprint=p.fingerprint, actor_type="user", **context)
    opts = {**context, "project_root": root, "rerun_executor": orch.model_rerun_executor(root)}
    running = asyncio.run(orch.execute_confirmed_operation(record.record_id, **opts))
    child = running.outputs["target_run_id"]
    manifest = root / "runs" / child / "run_manifest.json"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if manifest.exists() and json.loads(manifest.read_text()).get("status") in {"completed", "failed"}:
            break
        time.sleep(.05)
    final = asyncio.run(orch.execute_confirmed_operation(record.record_id, allow_recovery=True, **opts))
    assert final.status == "completed" and final.verification["checks"]["rerun_of"], final.error
    ref = {"run_id": child, "artifact_id": json.loads(manifest.read_text())["model_routing"]["effective_model_id"]}
    plan = replace(orch._bound_plan(SESSION), completion_evidence={"models": [ref]})
    [choice] = delivery_check(root, plan, session_id=SESSION)["method_choices"]
    assert choice["family"] == "ols" and choice["status"] == "override"
    assert choice["reason"] == reason and choice["operation_record_id"] == record.record_id
    assert choice["primary"]["run_id"] == child and choice["source"]["run_id"] == case.run_id


def test_legacy_inspection_with_no_saved_conversation_has_no_delivery_receipt(analysis):
    from workbench.agent.delivery import delivery_check

    plan = analysis.orchestrator._bound_plan(SESSION)
    result = delivery_check(analysis.project, plan, session_id="missing-conversation")
    assert not result.get("method_choices") and "method_choice:override_reason" not in result["missing"]


def test_same_data_bytes_from_an_independent_run_do_not_prove_advice_provenance(fits):
    from types import SimpleNamespace
    from workbench.agent.delivery import delivery_check
    from workbench.agent.plans import Plan
    from workbench.agent.session import JsonlSessionRepository

    project, contract, runs = fits
    repository = JsonlSessionRepository(project / "workbench")
    repository.create_session(SESSION, role="chain", chain_id="independent")
    case = SimpleNamespace(contract=contract, repository=repository)
    delivered(case, receipt(case, "binary", "owns_home"))
    plan = Plan("p", 1, "draft", "Compare the probability models.", (), (), (), completion=contract,
                completion_evidence={"models": [runs["probit"]], "sensitivity": [runs["logit"]]})
    check = delivery_check(project, plan, session_id=SESSION)
    assert "outcome_family:model:served_family" not in check["missing"]
    assert not check.get("method_choices")
