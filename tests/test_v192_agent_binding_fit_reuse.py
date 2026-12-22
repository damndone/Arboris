"""Fit reuse and declared inputs for uploaded data."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_completion_request_refs import analysis
from tests.test_agent_routes import _config
from tests.test_v192_agent_completion_advice import SESSION, delivered, receipt
from workbench.agent.model import ModelStreamEvent
from workbench.agent.proposals import ProposalAdmissionConflict, ProposalInvocation, ProposalStore
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app
from workbench.cli_agent import run_headless
from workbench.projects import create_project


def request():
    return dict(session_id="s", chain_id="c", operation_id="operation.multi_step",
                target={"run_id": "r", "node_ref": "cleaned"},
                preconditions={"active_head_run_id": "r", "source_artifact_fingerprint": "source"},
                changes={"steps": [{"step_id": "fit", "operation_id": "model.genesis",
                                    "spec": {"model_family": "ols", "covariance": "robust", "predictors": ["x"]}}]},
                expected_effect=["fit"], evidence_refs=[], risks=[])


def test_distinct_invocations_share_a_fit_across_commands_and_process_local_stores(tmp_path):
    def submit(index):
        return ProposalStore(tmp_path).create_prepared(invocation=ProposalInvocation(str(index), 1, str(index)),
                                                      command_id=str(index), fit_scope="same policy", **request())
    with ThreadPoolExecutor(4) as workers:
        proposals = list(workers.map(submit, range(4)))
    assert len({p.proposal_id for p in proposals}) == 1
    store = ProposalStore(tmp_path)
    first = proposals[0]
    assert store.create(**request(), command_id="queued", fit_scope="same policy") == first
    reworded = {**request(), "expected_effect": ["estimate the same association"]}
    variant = store.create_prepared(**reworded, invocation=ProposalInvocation("reword", 1, "x"), fit_scope="same policy")
    assert variant == first
    assert store.create_prepared(**reworded, invocation=ProposalInvocation("reword", 1, "x"), fit_scope="same policy") == first
    assert all(submit(i) == first for i in range(4))
    assert len(list(store.proposals_dir.glob("*.jsonl"))) == 1
    assert len(list((store.proposals_dir / "prepared").glob("*.jsonl"))) == 5
    for changes in ({"session_id": "other"}, {"chain_id": "other"}, {"target": {"run_id": "other"}},
                    {"preconditions": {"source_artifact_fingerprint": "new"}}, {"fit_scope": "changed rules"}, {"risks": ["new warning"]}):
        assert store.create(**{**request(), "fit_scope": "same policy", **changes}) != first
    for spec in ({"model_family": "iv_2sls"}, {"covariance": "unadjusted"}, {"predictors": ["z"]}):
        changed = request()
        changed["changes"]["steps"][0]["spec"].update(spec)
        assert store.create(**changed, fit_scope="same policy") != first
    compound = request()
    compound["changes"]["steps"].append({"operation_id": "report.compose"})
    assert store.create(**compound) != store.create(**compound)
    store.decline(first.proposal_id, actor_type="user")
    assert store.create(**request(), fit_scope="same policy") != first


def test_unindexed_legacy_prepared_invocation_recovers_only_its_original_request(tmp_path):
    store = ProposalStore(tmp_path)
    invocation = ProposalInvocation("legacy", 1, "call")
    args = {**request(), "proposal_id": "proposal_old", "command_id": "old"}
    old = store.create_prepared(**args, invocation=invocation)
    assert store.create_prepared(**args, invocation=invocation, fit_scope="current") == old
    changed = deepcopy(args)
    changed["changes"]["steps"][0]["spec"]["covariance"] = "unadjusted"
    with pytest.raises(ProposalAdmissionConflict):
        store.create_prepared(**changed, invocation=invocation, fit_scope="current")


def test_recover_interrupted_preparation_after_another_invocation_commits_the_fit(tmp_path, monkeypatch):
    from workbench.agent import proposals
    store = ProposalStore(tmp_path)
    real_append = proposals.append_jsonl_atomic
    def stop_after_prepared(path, row):
        if path.parent == store.proposals_dir:
            raise RuntimeError("interrupted")
        real_append(path, row)
    first = dict(invocation=ProposalInvocation("first", 1, "first"), command_id="original", **request())
    with monkeypatch.context() as patch:
        patch.setattr(proposals, "append_jsonl_atomic", stop_after_prepared)
        with pytest.raises(RuntimeError, match="interrupted"):
            store.create_prepared(**first)
    other = store.create_prepared(invocation=ProposalInvocation("second", 1, "second"), command_id="queued",
                                  **{**request(), "expected_effect": ["same fit"]})
    assert store.create_prepared(**first) == other
    assert len(list(store.proposals_dir.glob("*.jsonl"))) == 1


@pytest.mark.parametrize("legacy", [True, False])
def test_reuse_requires_original_claim_and_verified_effect_without_reading_messages(tmp_path, monkeypatch, legacy):
    from dataclasses import replace
    from types import SimpleNamespace
    from tests.test_v192_agent_completion_fit_receipt import _ask, _arguments, confirm, slope_case
    from workbench.agent.operation_requests import OperationRequest
    from workbench.agent.tools import ToolVisibleError
    from workbench.operation_approvals import OperationApprovalStore

    case, step = slope_case(tmp_path, monkeypatch)
    service = case.orchestrator
    offered = _ask(case, _arguments(case, [step]))
    current = OperationRequest.from_arguments(offered.output["proposal"])
    scope = dict(session_id="chain-session", chain_id="chain-a")
    if legacy:
        proposal = service.proposal_store.create(**vars(current), **scope, proposal_id="proposal_old")
        offered = SimpleNamespace(output={"proposal": proposal.to_dict()})
    else:
        proposal = service.proposal_store.latest_revision(offered.output["proposal"]["proposal_id"])
    record = confirm(case, offered)
    assert record.status == "completed"

    def reuse():
        return (service.prior_fit_result(current, **scope) if legacy
                else service.confirmed_fit_receipt(proposal))
    assert reuse()["operation"]["record_id"] == record.record_id
    if legacy:
        assert service.prior_fit_result(replace(current, risks=["changed"]), **scope) is None
        assert service.prior_fit_result(replace(current, evidence_refs=["new"]), **scope) is None
    changed = deepcopy(record.outputs)
    changed["workflow_state"]["steps"]["slope"]["model_branches"][0]["run_id"] = "unexpected"
    for invalid in (replace(record, outputs=changed), replace(record, outputs={**record.outputs, "run_id": "unexpected"}),
                    replace(record, verification={"passed": 1}), replace(record, effect_status="pending"),
                    replace(record, projection_status="pending"), replace(record, error="bad"),
                    replace(record, execution={**record.execution, "execution_key": "changed"}),
                    replace(record, actor_type="forged"), replace(record, changes={})):
        with monkeypatch.context() as patch, pytest.raises(ToolVisibleError, match="(?i)reconcile"):
            patch.setattr(service.operation_store, "for_confirmation", lambda _: invalid)
            reuse()
    from workbench.agent import session
    from workbench.agent.operation_records import OperationRecordStore

    lookup = OperationRecordStore.for_confirmation
    def missing_child(store, review):
        return None if review.proposal_id != record.proposal_id else lookup(store, review)
    with monkeypatch.context() as patch, pytest.raises(ToolVisibleError, match="(?i)reconcile"):
        patch.setattr(OperationRecordStore, "for_confirmation", missing_child)
        reuse()
    for index in range(12):
        service.repository.append(scope["session_id"], "custom_message",
                                  {"message_type": "note", "content": str(index)})
    read, decoded = session._entry_at, []
    def track(*args):
        item = read(*args)
        decoded.append(item.payload.get("message_type"))
        return item
    monkeypatch.setattr(session, "_entry_at", track)
    monkeypatch.setattr(service.repository, "get_branch", lambda *_a, **_kw: pytest.fail("Use the confirmation index"))
    assert reuse()["executed"] is True
    if not legacy:
        assert service.prior_fit_result(current, **scope) is None
    assert decoded == (["operation_confirmation"] if legacy else [])
    OperationApprovalStore(service.operation_store.root).revoke(record.execution["approval_id"], actor_type="user")
    with pytest.raises(ToolVisibleError, match="(?i)reconcile") as refused:
        reuse()
    assert "decide" in refused.value.refusal_fix


@pytest.mark.parametrize("label", ["refit_logit", "fit_logit"])
def test_one_rerun_reason_addressed_to_the_actual_node_reaches_confirmation(analysis, label):
    case = analysis
    node_index = json.loads((case.project / "runs" / case.run_id / "node_index.json").read_text())
    node = next(key for key in node_index if key.startswith("model:"))
    delivered(case, receipt(case, "binary"))
    reason = "The delivered binary-outcome advice calls for a logit fit."
    def run(reasons):
        arguments = {"operation_id": "model.rerun", "target": {"run_id": case.run_id, "node_ref": node},
                     "preconditions": {"active_head_run_id": case.run_id}, "changes": {"model_type": "logit"},
                     "evidence_refs": [node], "expected_effect": ["Fit logit"], "risks": ["Interpret log odds"],
                     "method_choice_reasons": reasons}
        return asyncio.run(case.orchestrator.tool_registry("chain-a").execute({
            "tool_call_id": "refit", "tool_id": "run_operation", "arguments": arguments}, session_id=SESSION))

    offered = {"step_id": label, "branch_id": node, "reason": reason}
    for reasons in ([offered | {"branch_id": "another-model"}], [offered, offered]):
        rejected = run(reasons)
        assert not rejected.ok
    result = run([offered])
    assert result.ok and result.output["requires_confirmation"], result.error_details
    proposal = case.orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
    [declaration] = [e for e in case.repository.get_branch(SESSION) if e.entry_type == "method_choice_declaration"]
    assert declaration.payload["reasons"] == [{"reason": reason}]
    assert declaration.payload["target"] == proposal.target
    assert "method_choice:" + declaration.entry_id in proposal.evidence_refs
    assert not case.orchestrator.operation_store.list_records()


def test_main_reviews_verified_upload_without_a_placeholder_run(tmp_path):
    root = create_project(tmp_path, "uploads").root
    params = {"project_root": str(root)}
    fit = {"model_type": "ols", "y": "wage", "x": ["school"], "covariance": "robust"}
    calls = [("inspect_uploaded_draft", {}), ("propose_uploaded_fit", {"model_params": {**fit, "y": ["wage"]}}),
                  ("propose_uploaded_fit", {"model_params": fit})]

    class Select:
        config = _config()

        async def stream(self, request):
            selected = calls.pop(0) if calls and request.tools else None
            if selected is None:
                yield ModelStreamEvent.text_delta(request.request_id, "The approved wage model is available.")
                yield ModelStreamEvent.done(request.request_id, "stop")
                return
            tool, args = selected
            yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_id": tool, "tool_call_id": tool, "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    csv = b"wage,school\n" + "".join(f"{i + i % 3},{i}\n" for i in range(40)).encode()
    with headless_runtime_scope(adapter_factory=lambda _: Select(), config=_config()), TestClient(app) as c:
        upload = c.post("/uploads", data=params, files={"file": ("sample.csv", csv, "text/csv")}).json()
        stored = c.post("/pipeline-drafts/genesis", params=params, json={
            "filename": "sample.csv", "upload_sha256": upload["sha256"], "columns": ["client_only"]}).json()
        ref = {"draft_id": stored["draft"]["draft_id"], "draft_hash": stored["draft_hash"]}
        create = {"role": "main", "context_packet": {"scope": "global_project", "genesis_draft": ref, "columns": ["client_only"]}}
        other_root = create_project(tmp_path, "other").root
        assert c.post("/agent/sessions", params={"project_root": str(other_root)}, json=create).status_code == 409
        session = c.post("/agent/sessions", params=params, json=create).json()["session_id"]
        result = asyncio.run(run_headless(root, "Inspect the upload and fit the wage model.", session_id=session,
                                         mode="ask", execution_policy="proposal_only", on_event=lambda _: None))
        proposal, = result["pending_proposals"]
        assert not list((root / "runs").glob("*/run_manifest.json"))
        assert proposal["preconditions"]["genesis_draft"] == ref and "run_id" not in proposal["target"]
        assert list((root / "data/pipeline_drafts").glob("draft_*.json")) == [root / "data/pipeline_drafts" / (ref["draft_id"] + ".json")]
        messages = c.get(f"/agent/sessions/{session}", params=params).json()["messages"]
        header = json.loads(next(m["content"] for m in messages if m["name"] == "inspect_uploaded_draft"))["output"]
        bad_fit = next(m for m in messages if m["name"] == "propose_uploaded_fit" and "model_params.y" in m["content"])
        assert "expected string" in bad_fit["content"]
        assert "model_params" not in header
        assert header["columns"] == ["wage", "school"] and header["upload_sha256"] == upload["sha256"]
        url = f"/agent/sessions/{session}/proposals/{proposal['proposal_id']}/confirm"
        approved = {"revision": proposal["revision"], "fingerprint": proposal["fingerprint"]}
        assert c.post(url, params=params, json={**approved, "active_head_run_id": "draft:" + ref["draft_id"]}).status_code == 409
        from workbench.agent.genesis_upload import candidate
        from workbench.lineage.pipeline_drafts import PipelineDraftStore
        checkpoint, _ = candidate(root, ref, fit)
        PipelineDraftStore(root).create(checkpoint)
        assert not list((root / "runs").glob("*/run_manifest.json"))
        response = c.post(url, params=params, json=approved)
        assert response.status_code == 200, response.text
        record = response.json()["operation"]
        assert record["status"] == "completed", record.get("error")
        projection = c.get(f"/agent/sessions/{session}/operations/{record['record_id']}", params=params)
        assert projection.status_code == 200, projection.text
        run = root / "runs" / record["outputs"]["run_id"]
        assert (run / "model_results/ols_1.json").is_file()
        assert c.post(url, params=params, json=approved).json()["operation"]["record_id"] == record["record_id"]
        calls.append(("propose_uploaded_fit", {"model_params": fit}))
        repeated = asyncio.run(run_headless(root, "Check the identical fit again.", session_id=session, mode="ask",
                                            execution_policy="proposal_only", on_event=lambda _: None))
        assert not repeated["pending_proposals"]
        messages = c.get(f"/agent/sessions/{session}", params=params).json()["messages"]
        receipt = json.loads(next(m["content"] for m in reversed(messages) if m["name"] == "propose_uploaded_fit"))["output"]
        assert receipt["executed"] and receipt["reused"] and receipt["operation"]["record_id"] == record["record_id"]
        assert receipt["operation"]["run_id"] == run.name
        assert len(list((root / "runs").glob("*/run_manifest.json"))) == 1
        from workbench.agent.genesis_upload import fit_receipt
        from workbench.agent.operation_records import OperationRecordStore

        saved = OperationRecordStore(root / "workbench").get(record["record_id"])
        key = saved.execution["execution_key"]
        assert fit_receipt(root, saved, checkpoint, key, run.name).outputs == saved.outputs
        snapshot = run / "executed_pipeline_draft.json"
        original = snapshot.read_bytes()
        snapshot.write_text(json.dumps({**json.loads(original), "executed_draft_hash": "different"}))
        with pytest.raises(ValueError, match="no longer matches"):
            fit_receipt(root, saved, checkpoint, key, run.name)
        snapshot.write_bytes(original)
        path = PipelineDraftStore(root).dedupe_path(checkpoint["draft_id"], key)
        path.rename(path.with_suffix(".lost"))
        with pytest.raises(ValueError, match="matching execution"):
            fit_receipt(root, saved, checkpoint, key, run.name)
        assert not path.exists(), "Never submit a replacement first fit without an execution witness"


def _aggregation(label, output="mean_amount"):
    return {"step_id": label, "operation_id": "data.aggregate", "spec": {
        "group_by": ["unit"], "aggregations": [{"column": "amount", "func": "mean", "output": output}]}}


def test_data_transform_identity_ignores_only_local_labels_under_one_scope(tmp_path):
    def submit(index, output="mean_amount", scope="same", **changes):
        args = {**request(), "changes": {"steps": [_aggregation(f"table_{index}", output)]}, **changes}
        return ProposalStore(tmp_path).create_prepared(invocation=ProposalInvocation(str(index), 1, str(index)),
                                                       command_id=str(index), fit_scope=scope, **args)
    with ThreadPoolExecutor(4) as workers:
        rows = list(workers.map(submit, range(4)))
    assert len({p.proposal_id for p in rows}) == 1
    first = rows[0]
    assert submit(0) == first and submit(1) == first
    for i, variant in enumerate(({"output": "other"}, {"scope": "new"}, {"session_id": "other"},
                                 {"risks": ["review"]}, {"preconditions": {"source_artifact_fingerprint": "other"}},
                                 {"target": {"run_id": "other"}}, {"evidence_refs": ["other"]}), 10):
        assert submit(i, **variant) != first


def test_a_renamed_completed_table_uses_its_verified_receipt(tmp_path, monkeypatch):
    import pandas as pd
    from tests.test_agent_plan_preflight import _arguments, _execute_tool
    from tests.test_v192_agent_chain_two_period import confirm, design_fixture

    frame = pd.DataFrame({"unit": ["a", "b"] * 10, "amount": range(20)})
    case = design_fixture(tmp_path, monkeypatch, frame)
    def submit(label, output="mean_amount"):
        return _execute_tool(case, "run_operation", _arguments(case, [_aggregation(label, output)]))
    ready = submit("table")
    assert ready.ok and ready.output["requires_confirmation"], ready
    done = confirm(case, ready)
    assert done.status == "completed", done.error
    count = len(case.orchestrator.operation_store.list_records())
    second = submit("renamed")
    assert second.ok and second.output.get("reused") and second.output.get("executed"), second
    assert second.output["operation"]["record_id"] == done.record_id
    assert len(case.orchestrator.operation_store.list_records()) == count
    view, = case.orchestrator.context_provider.executed_workflow_results(done)
    lookup = view["read_table_with"]
    assert second.output["datasets"] == [{"step_id": "table", **lookup["arguments"]}]
    assert _execute_tool(case, lookup["tool"], lookup["arguments"]).ok
    assert submit("changed", "other").output["requires_confirmation"]
    from workbench.services.research_history import registered_workflow_source

    produced = done.outputs["workflow_state"]["steps"]["table"]["produced_dataset"]
    path = registered_workflow_source(case.project_root, produced).path
    with path.open("ab") as data:
        data.write(b"extra")
    corrupted = submit("changed_after_execution")
    assert not corrupted.ok and "Reconcile" in str(corrupted)
    assert len(case.orchestrator.operation_store.list_records()) == count
    session, _ = case.orchestrator._chain("chain-a")
    case.orchestrator.repository.append(session, "message", {"role": "user", "content": "Repeat the aggregation."})
    assert submit("renewed").output["requires_confirmation"]


def test_table_graph_identity_normalizes_references_but_not_values():
    from workbench.repository.proposals import fit_identity, table_request

    def graph(label, key):
        first = _aggregation(label)
        second = {"step_id": "later", "operation_id": "data.subset", "depends_on": [label], "spec": {
            "columns": [key], "source": {"from_step": label, "output": "produced_dataset"}}}
        return {**request(), "operation_version": "v1", "changes": {"steps": [first, second]}}

    same = graph("name", "name")
    assert fit_identity(same) == fit_identity(graph("renamed", "name"))
    assert fit_identity(same) != fit_identity(graph("renamed", "renamed"))
    for op in ("data.merge", "code.execute", "data.export", "data.unknown"):
        other = {**_aggregation("a"), "operation_id": op}
        assert not table_request(same["operation_id"], {"steps": [other]}, same["preconditions"])
