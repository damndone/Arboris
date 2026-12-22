"""Offline public-entry parity and exact CF4 receipt recovery."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import json
import pytest

from tests.test_notebook_capability_binding import _service_with_catalog, _propose_registered
from tests.test_capability_notebook_binding import _exploration_draft
from tests.test_notebook_routes import make_project
from workbench.agent.notebook.errors import OptionRevisionStale
from workbench.agent.notebook.capability_adapter import prepare_operation
from workbench.capability_factory.notebook_bridge import NotebookExecutionDispatch
from workbench.agent.operations import OperationRecordStore
from workbench.operation_approvals import OperationApprovalStore


def _case(tmp_path, monkeypatch):
    project = make_project(tmp_path, name="project.alpha")
    service, notebook, binding, _ = _service_with_catalog(project, operations=("fit", "summarize"))
    context = service.compile_context(notebook.notebook_id)
    revision = _propose_registered(service, notebook, context, "exploration")
    service.record_decision(notebook.notebook_id, revision.option_id, decision="selected", actor="user")
    materialization = SimpleNamespace(materialization_id="mat", option_id=revision.option_id,
        option_revision=revision.option_revision, capability_resolution_binding_ref=binding.content_digest,
        draft_id="draft", draft_hash="sha256:" + "d"*64)
    draft = SimpleNamespace(draft={"draft_id":"draft", "graph":{"nodes":[]}}, draft_hash=materialization.draft_hash)
    monkeypatch.setattr(service.store, "read_materialization", lambda *args:materialization)
    def materialize(*args, **kwargs):
        view = service.store.read_option(notebook.notebook_id, revision.option_id)
        if view.lifecycle_status == "selected":
            service._transition(notebook.notebook_id, view, to_status="materialized", actor="system", reason="test")
        current_materialization = SimpleNamespace(**{**vars(materialization),
            "option_revision": view.current_revision.option_revision})
        return SimpleNamespace(materialization=current_materialization, draft=draft)
    monkeypatch.setattr(service, "materialize_option", materialize)
    calls = []
    class Gateway:
        def dispatch(self, **kwargs):
            lease = kwargs["authorization"]
            approval = OperationApprovalStore(project / "workbench").read(lease.approval_id)
            assert approval["fingerprint"] == lease.approval_fingerprint
            assert approval["status"] == "claimed"
            calls.append(lease)
            return NotebookExecutionDispatch(authorization_id=lease.authorization_id,
                run_intent_id=lease.run_intent_id, status="running", run_id="run_fixture",
                attempt_id="attempt_fixture", receipt_ref="a"*64)
    service.execution_gateway = Gateway()
    return service, notebook, revision, context, calls


@pytest.mark.parametrize("entry", ["notebook", "agent"])
def test_entry_points_share_project_deny_before_materialization(tmp_path, monkeypatch, entry):
    service, notebook, revision, context, calls = _case(tmp_path, monkeypatch)
    root = service.project_root / "workbench"
    root.mkdir(exist_ok=True)
    (root / "agent-permissions.json").write_text(json.dumps({"deny":[{"class":"analyze"}]}))
    with pytest.raises(PermissionError, match="denies"):
        if entry == "notebook":
            service.confirm_and_execute(notebook.notebook_id, revision.option_id, context=context)
        else:
            from workbench.agent.session import JsonlSessionRepository
            from workbench.agent.events import AgentEventStream
            from workbench.agent.orchestrator import WorkbenchOrchestrator
            from workbench.agent.notebook.agent_bridge import publish_option
            repository = JsonlSessionRepository(root)
            repository.create_session("main", chain_id="project", role="main")
            orchestrator = WorkbenchOrchestrator(repository, AgentEventStream(root), main_session_id="main",
                operation_registry=service.registry)
            proposal = publish_option(service, orchestrator, session_id="main",
                notebook_id=notebook.notebook_id, revision=revision)
            orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
                fingerprint=proposal.fingerprint, actor_type="user",
                current_context_fingerprint=proposal.preconditions.get("context_fingerprint"),
                current_active_head_run_id=proposal.preconditions.get("active_head_run_id"))
    assert not calls
    assert service.store.read_option(notebook.notebook_id, revision.option_id).lifecycle_status == "selected"


@pytest.mark.parametrize(
    ("revoke_after_dispatch", "revalidate_after_dispatch"),
    [(False, False), (True, False), (False, True)],
)
def test_capability_dispatch_uses_one_approval_and_restart_reads_original_receipt(
    tmp_path, monkeypatch, revoke_after_dispatch, revalidate_after_dispatch
):
    service, notebook, revision, context, calls = _case(tmp_path, monkeypatch)
    orchestrator, record = prepare_operation(service, notebook.notebook_id, revision.option_id)
    approval_id = record.execution["approval_id"]
    dispatch = service.confirm_and_execute(notebook.notebook_id, revision.option_id,
        context=context, operation_record=record)
    assert len(calls) == 1 and calls[0].approval_id == approval_id
    assert dispatch.status == "running"
    current = OperationRecordStore(service.project_root / "workbench").get(record.record_id)
    assert current.outputs["capability_dispatch"] == dispatch.to_dict()
    if revoke_after_dispatch:
        OperationApprovalStore(service.project_root / "workbench").revoke(approval_id, actor_type="user")
    if revalidate_after_dispatch:
        draft = _exploration_draft(capability_id="capability.registered")
        changed = replace(draft.proposal, preconditions={
            **draft.proposal.preconditions, "source_fingerprint": "source-at-new-revision"
        })
        from workbench.agent.notebook.errors import OptionNotRevalidatable
        from workbench.agent.notebook.store import StoredRevision

        with pytest.raises(OptionNotRevalidatable):
            service.revalidate_option(notebook.notebook_id, revision.option_id, context=context,
                                      draft=replace(draft, proposal=changed))
        historical = replace(revision, option_revision=2, supersedes_option_revision=1,
                             lifecycle_status="executing")
        service._append_revision(notebook.notebook_id, StoredRevision(
            historical, changed, changed.canonical_hash(), capability_id=draft.capability_id,
        ), context=context)
        assert service.option_view(notebook.notebook_id, revision.option_id).current_revision == historical
    # A fresh controller recovers the actual persisted reply, without calling the gateway.
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    restarted = WorkbenchOrchestrator(orchestrator.repository, orchestrator.events,
        main_session_id=record.agent_session_id, operation_registry=service.registry)
    recovered = asyncio.run(restarted.execute_confirmed_operation(record.record_id,
        project_root=service.project_root, current_context_fingerprint=current.preconditions.get("context_fingerprint"),
        current_active_head_run_id=current.preconditions.get("active_head_run_id"),
        notebook_service=service, allow_recovery=True))
    assert recovered.outputs["capability_dispatch"] == dispatch.to_dict()
    assert recovered.execution["approval_id"] == approval_id
    assert len(calls) == 1


@pytest.mark.parametrize("boundary", ["card", "dispatch"])
def test_operation_version_is_part_of_reviewed_option_identity(tmp_path, monkeypatch, boundary):
    from workbench.agent.notebook.agent_bridge import current_binding_context
    from workbench.agent.notebook.capability_adapter import approved_option_revision

    service, book, revision, _, calls = _case(tmp_path, monkeypatch)
    _, record = prepare_operation(service, book.notebook_id, revision.option_id)
    view = service.option_view(book.notebook_id, revision.option_id)
    binding = {"notebook_id": book.notebook_id, "option_id": view.option_id,
               "option_revision": revision.option_revision,
               "typed_proposal_id": revision.typed_proposal_id,
               "typed_proposal_revision": revision.typed_proposal_revision}

    def check(operation):
        if boundary == "card":
            return current_binding_context(service, binding, operation)
        return approved_option_revision(operation, view)

    assert check(record)
    with pytest.raises(OptionRevisionStale):
        check(replace(record, operation_version="another"))
    assert not calls


def test_gateway_receipt_cannot_transition_a_concurrent_revalidation(tmp_path, monkeypatch):
    service, book, revision, context, calls = _case(tmp_path, monkeypatch)
    nb, key = book.notebook_id, revision.option_id
    _, record = prepare_operation(service, nb, key)
    dispatch = service.execution_gateway.dispatch

    def replan(**kwargs):
        reply = dispatch(**kwargs)
        service.revalidate_option(nb, key, context=context,
                                  draft=_exploration_draft(capability_id="capability.registered"))
        return reply

    monkeypatch.setattr(service.execution_gateway, "dispatch", replan)
    reply = service.confirm_and_execute(nb, key, context=context, operation_record=record)
    view = service.option_view(nb, key)
    assert len(calls) == 1 and reply.status == "running"
    assert view.current_revision.option_revision == 2
    assert view.lifecycle_status == "materialized" and not view.executions
    rows = [json.loads(line) for line in service.store._option_path(nb, key).read_text().splitlines()]
    receipts = [r for r in rows if r["record_type"] == "capability_dispatch_receipt"]
    assert [r["option_revision"] for r in receipts] == [1]


def test_preparing_an_option_cannot_confirm_a_different_revision(tmp_path, monkeypatch):
    from workbench.repository.proposals import ProposalStore
    from workbench.agent.notebook.capability_adapter import capability_proposal_id

    service, book, revision, _, calls = _case(tmp_path, monkeypatch)
    nb, key = book.notebook_id, revision.option_id
    typed = service.option_view(nb, key).current_stored_revision.proposal
    store = ProposalStore(service.project_root / "workbench")
    pid = capability_proposal_id(nb, key, revision)
    store.create(session_id=f"agent_notebook_{nb}", chain_id=f"notebook:{nb}", proposal_id=pid,
                 **vars(typed.request_for_revision(revision)))
    store.revise(pid, base_revision=1, changes={"operation": "fit"})
    with pytest.raises(OptionRevisionStale):
        prepare_operation(service, nb, key)
    assert store.latest_revision_status(pid)[1] == "pending"
    assert not calls


def test_revalidation_preserves_materialize_only(tmp_path, monkeypatch):
    service, book, revision, context, calls = _case(tmp_path, monkeypatch)
    nb, key = book.notebook_id, revision.option_id
    path = service.store._option_path(nb, key)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[1]["revision"]["execution_modes"] = ["materialize_only"]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    updated = service.revalidate_option(nb, key, context=context,
                                        draft=_exploration_draft(capability_id="capability.registered"))
    assert updated.execution_modes == ("materialize_only",)
    with pytest.raises(OptionRevisionStale):
        prepare_operation(service, nb, key)
    assert not calls


def test_reviewed_fields_preserve_exact_column_identity():
    typed = _exploration_draft(capability_id="capability.registered").proposal
    typed = replace(typed, changes={"column": "café"})
    request = typed.to_operation_request()
    assert typed.matches_operation(request)
    assert not typed.matches_operation(replace(request, changes={"column": "cafe\u0301"}))


def test_revoked_capability_approval_does_not_materialize_or_dispatch(tmp_path, monkeypatch):
    service, notebook, revision, context, calls = _case(tmp_path, monkeypatch)
    _, record = prepare_operation(service, notebook.notebook_id, revision.option_id)
    OperationApprovalStore(service.project_root / "workbench").revoke(record.execution["approval_id"], actor_type="user")
    with pytest.raises(ValueError, match="revoked"):
        service.confirm_and_execute(notebook.notebook_id, revision.option_id, context=context, operation_record=record)
    assert not calls
    assert service.store.read_option(notebook.notebook_id, revision.option_id).lifecycle_status == "selected"


@pytest.mark.parametrize("entry", ["notebook", "common_operation"])
def test_capability_approval_cannot_start_a_revalidated_option(tmp_path, monkeypatch, entry):
    service, notebook, revision, context, calls = _case(tmp_path, monkeypatch)
    orchestrator, record = prepare_operation(service, notebook.notebook_id, revision.option_id)
    replacement = service.revalidate_option(
        notebook.notebook_id, revision.option_id, context=context,
        draft=_exploration_draft(capability_id="capability.registered"),
    )
    assert replacement.option_revision == 2
    assert replacement.typed_proposal_id == revision.typed_proposal_id
    assert replacement.typed_proposal_revision == revision.typed_proposal_revision

    with pytest.raises(OptionRevisionStale, match="changed after operation approval"):
        if entry == "notebook":
            service.confirm_and_execute(notebook.notebook_id, revision.option_id,
                context=context, operation_record=record)
        else:
            asyncio.run(orchestrator.execute_confirmed_operation(
                record.record_id, project_root=service.project_root,
                current_context_fingerprint=record.preconditions.get("context_fingerprint"),
                current_active_head_run_id=record.preconditions.get("active_head_run_id"),
                notebook_service=service,
            ))

    approval = OperationApprovalStore(service.project_root / "workbench").read(record.execution["approval_id"])
    assert approval["status"] == "approved"
    assert not calls
    assert service.store.read_option(notebook.notebook_id, revision.option_id).lifecycle_status == "selected"


def test_expired_approval_does_not_start_capability_after_restart(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    import workbench.operation_approvals as approvals
    service, notebook, revision, context, calls = _case(tmp_path, monkeypatch)
    _, record = prepare_operation(service, notebook.notebook_id, revision.option_id)
    approval = OperationApprovalStore(service.project_root / "workbench").read(record.execution["approval_id"])
    after = datetime.fromisoformat(approval["expires_at"]) + timedelta(seconds=1)
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return after
    monkeypatch.setattr(approvals, "datetime", Later)
    with pytest.raises(ValueError, match="expired"):
        service.confirm_and_execute(notebook.notebook_id, revision.option_id, context=context, operation_record=record)
    assert not calls
    assert service.store.read_option(notebook.notebook_id, revision.option_id).lifecycle_status == "selected"
