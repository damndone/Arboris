"""Public plan approval fixes exact criteria before granting plan authority."""
from workbench.http import agent_route_runtime

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from tests.test_agent_continue_route import _session
from tests.test_agent_routes import _config
from workbench import analysis_ledger
from workbench.agent import plans
from workbench.agent.session import JsonlSessionRepository
from workbench.app import app


def _draft(question, criteria, step, *, budget=None):
    return plans.merge(None, question=question, criteria=criteria, steps=(step,), budget=budget, allowed_classes=None)


def _change(previous, question, criteria, steps):
    return plans.merge(previous, question=question, criteria=criteria, steps=steps, budget=None, allowed_classes=None)


def _fixture(tmp_path, monkeypatch):
    from workbench.http import agent_routes
    root = tmp_path / 'project'
    root.mkdir()
    monkeypatch.setattr(agent_route_runtime, 'load_llm_config', _config)
    client = TestClient(app, base_url='http://127.0.0.1', raise_server_exceptions=False)
    session = _session(client, root)
    store = plans.PlanStore(root / 'workbench')
    draft = _draft(
        'Does x predict y?', ['Report estimate and uncertainty'], plans.PlanStep('fit', 'Fit', ('model.genesis',)), budget={'steps': 2})
    store.save(session, draft)
    def no_provider(*args, **kwargs):
        raise AssertionError('Approval never initializes or calls a provider')
    monkeypatch.setattr(agent_route_runtime, 'load_llm_config', no_provider)
    monkeypatch.setattr(agent_route_runtime, 'OpenAICompatibleModelAdapter', no_provider)
    def approve(version=draft.version):
        return client.post(f'/agent/sessions/{session}/plan/approve',
                           params={'project_root': str(root)}, json={'version': version})
    return root, session, store, draft, approve


def test_approval_records_exact_criteria_once_and_stale_version_records_nothing(tmp_path, monkeypatch):
    root, session, store, draft, approve = _fixture(tmp_path, monkeypatch)
    assert approve(99).status_code == 409
    assert analysis_ledger.read(root) == []
    response = approve()
    assert response.status_code == 200, response.text
    [event] = analysis_ledger.read(root)
    assert event['event_type'] == 'criteria_fixed'
    assert event['session_id'] == session
    assert event['plan_id'] == draft.plan_id and event['plan_version'] == draft.version
    assert event['plan_snapshot'] == draft.to_dict()
    assert event['inferential_steps'] == 0 and event['steps'] == []
    assert event['at'] <= store.current(session).approved_at
    assert approve().json() == response.json()
    assert len(analysis_ledger.read(root)) == 1
    assert len(store.history(session)) == 2
    messages = JsonlSessionRepository(root / 'workbench').get_branch(session)
    assert sum(e.payload.get('message_type') == 'agent_plan_approved' for e in messages) == 1


def test_ledger_failure_cannot_grant_plan_authority(tmp_path, monkeypatch):
    root, session, store, draft, approve = _fixture(tmp_path, monkeypatch)
    def fail(*args, **kwargs):
        raise OSError('test ledger write failure')
    monkeypatch.setattr(analysis_ledger, 'record_plan_event_once', fail)
    assert approve().status_code == 500
    assert store.current(session) == draft
    assert not any(e.payload.get('message_type') == 'agent_plan_approved'
                   for e in JsonlSessionRepository(root / 'workbench').get_branch(session))


def test_failed_plan_commit_retries_the_same_criteria_event(tmp_path, monkeypatch):
    root, session, store, draft, approve = _fixture(tmp_path, monkeypatch)
    original = plans.PlanStore._append
    def fail(self, session_id, plan):
        raise OSError('test before plan append')
    monkeypatch.setattr(plans.PlanStore, '_append', fail)
    assert approve().status_code == 500
    [intent] = analysis_ledger.read(root)
    assert store.current(session) == draft
    monkeypatch.setattr(plans.PlanStore, '_append', original)
    assert approve().status_code == 200
    assert analysis_ledger.read(root) == [intent]


def test_failed_session_notice_is_repaired_without_reapproving_or_duplicate_criteria(tmp_path, monkeypatch):
    root, session, store, draft, approve = _fixture(tmp_path, monkeypatch)
    original = JsonlSessionRepository.append_once
    def fail(self, session_id, entry_type, payload, **kwargs):
        if payload.get('message_type') == 'agent_plan_approved':
            raise OSError('test notice failure')
        return original(self, session_id, entry_type, payload, **kwargs)
    monkeypatch.setattr(JsonlSessionRepository, 'append_once', fail)
    assert approve().status_code == 500
    assert store.current(session).status == 'approved'
    [event] = analysis_ledger.read(root)
    monkeypatch.setattr(JsonlSessionRepository, 'append_once', original)
    assert approve().status_code == 200
    assert len(store.history(session)) == 2
    assert analysis_ledger.read(root) == [event]


def test_plan_mutations_serialize_current_version_across_instances(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    import time
    store = plans.PlanStore(tmp_path)
    draft = _draft('q', [], plans.PlanStep('a', 'A', ('model.genesis',)))
    store.save('s', draft)
    def change(_):
        other = plans.PlanStore(tmp_path)
        def increment(previous):
            time.sleep(.01)
            return replace(previous, version=previous.version + 1)
        return other.update('s', increment).version
    with ThreadPoolExecutor(max_workers=4) as pool:
        versions = list(pool.map(change, range(4)))
    assert sorted(versions) == [2, 3, 4, 5]
    assert [p.version for p in store.history('s')] == [1, 2, 3, 4, 5]


def test_changed_question_is_audited_before_replacing_the_plan(tmp_path):
    import asyncio
    from tests.test_read_only_analysis import _Fixture
    fixture = _Fixture(tmp_path)
    store = fixture.orchestrator.plan_store
    draft = _draft('old question', ['criterion'], plans.PlanStep('fit', 'Fit', ('model.genesis',)))
    store.save('chain-session', plans.approve(draft))
    result = asyncio.run(fixture.orchestrator.tool_registry('chain-a').execute({
        'tool_call_id': 'change', 'tool_id': 'update_plan', 'arguments': {
            'question': 'new question', 'criteria': ['criterion'],
            'steps': [{'step_id': 'fit', 'title': 'Fit', 'operation_ids': ['model.genesis']}]}
    }, session_id='chain-session'))
    assert result.ok and result.output['saved']
    [event] = analysis_ledger.read(fixture.project_root)
    assert event['event_type'] == 'question_change'
    assert event['plan_snapshot']['question'] == 'new question'
    assert store.current('chain-session').status == 'needs_approval'


def test_plan_edit_before_durable_grant_blocks_automatic_confirmation(tmp_path):
    from tests.test_read_only_analysis import _Fixture, _recode
    from tests.test_agent_execution_modes import _with_authority_runner
    fixture = _Fixture(tmp_path)
    orchestrator = fixture.orchestrator
    orchestrator.execution_mode = 'auto'
    _with_authority_runner(fixture)
    execute = orchestrator.read_only_runner
    store = orchestrator.plan_store
    draft = _draft('q', ['original'], plans.PlanStep('recode', 'Recode', ('data.recode',)))
    store.save('chain-session', plans.approve(draft))
    async def edit_and_execute(proposal, actor):
        store.update('chain-session', lambda old: _change(old, 'new q', ['new criterion'], old.steps))
        return await execute(proposal, actor)
    orchestrator.read_only_runner = edit_and_execute
    receipt = fixture.propose([_recode()])
    assert receipt['executed'] is False and 'plan changed' in receipt['error'].lower(), receipt
    assert orchestrator.proposal_store.latest_status(receipt['proposal_id']) == 'pending'
    assert orchestrator.operation_store.list_records() == []
    assert list((fixture.repository.root / 'operation-approvals').glob('*.jsonl')) == []
    assert store.current('chain-session').status == 'needs_approval'


def test_execution_completion_does_not_overwrite_a_plan_edited_during_the_operation(tmp_path):
    from tests.test_read_only_analysis import _Fixture, _recode
    from tests.test_agent_execution_modes import _with_authority_runner
    from workbench.operation_approvals import OperationApprovalStore

    fixture = _Fixture(tmp_path)
    orchestrator = fixture.orchestrator
    orchestrator.execution_mode = 'auto'
    _with_authority_runner(fixture)
    execute = orchestrator.execute_confirmed_operation
    store = orchestrator.plan_store
    draft = _draft('q', ['original'], plans.PlanStep('recode', 'Recode', ('data.recode',)))
    store.save('chain-session', plans.approve(draft))

    async def edit_and_execute(record_id, **kwargs):
        record = orchestrator.operation_store.get(record_id)
        approvals = OperationApprovalStore(fixture.repository.root)
        approval = approvals.read(record.execution['approval_id'])
        store.update('chain-session', lambda old: _change(old, 'new q', ['new criterion'], old.steps))
        retried = orchestrator.confirm_proposal(record.proposal_id, revision=record.proposal_revision,
            fingerprint=record.proposal_fingerprint, actor_type='approved_plan',
            current_context_fingerprint=kwargs['current_context_fingerprint'],
            current_active_head_run_id=kwargs['current_active_head_run_id'])
        assert retried.record_id == record_id and approvals.read(retried.execution['approval_id']) == approval
        return await execute(record_id, **kwargs)

    orchestrator.execute_confirmed_operation = edit_and_execute
    receipt = fixture.propose([_recode()])
    assert receipt['executed'] is True and receipt['operation']['status'] == 'completed'
    assert receipt['plan_update_conflict'] is True
    current = store.current('chain-session')
    assert current.version == 2 and current.question == 'new q'
    assert current.criteria == ('new criterion',) and current.status == 'needs_approval'
    assert current.steps[0].status == 'pending'


@pytest.mark.parametrize("restart", [None, "reload", "expired", "revoked", "deny", "ask", "actor", "context", "head", "wrong_grant", "legacy"])
@pytest.mark.parametrize('issued', [False, True])
def test_interrupted_confirmation_reuses_only_a_durable_grant_after_plan_edit(tmp_path, monkeypatch, issued, restart):
    from tests.test_read_only_analysis import FINGERPRINT, _Fixture, _recode
    from tests.test_agent_execution_modes import _with_authority_runner
    from workbench.operation_approvals import OperationApprovalStore

    fixture = _Fixture(tmp_path)
    orchestrator = fixture.orchestrator
    orchestrator.execution_mode = 'auto'
    _with_authority_runner(fixture)
    store = orchestrator.plan_store
    draft = _draft('Recode', ['original'], plans.PlanStep('recode', 'Recode', ('data.recode',)))
    store.save('chain-session', plans.approve(draft))
    if restart == "legacy":
        import json
        path = store._path("chain-session")
        row = json.loads(path.read_text())
        row.pop("delivery_request_sha256")
        row["task_requirements"] = {"status": "verified", "latest_request": {
            "kind": "user_message", "session_id": "chain-session", "entry_id": "original", "sha256": "b" * 64}}
        path.write_text(json.dumps(row) + "\n")
        assert store.current("chain-session").delivery_request_sha256 == "b" * 64
    issue = OperationApprovalStore.issue

    def interrupt(approvals, confirmation):
        if issued:
            issue(approvals, confirmation, ttl_seconds=0 if restart == "expired" else 300)
        raise OSError('interrupted before recording the grant on the operation')

    with monkeypatch.context() as patch:
        patch.setattr(OperationApprovalStore, 'issue', interrupt)
        failed = fixture.propose([_recode()])
    assert failed['executed'] is False and 'interrupted' in failed['error'], failed
    [record] = orchestrator.operation_store.list_records()
    assert record.status == 'pending' and 'approval_id' not in record.execution

    proposal = orchestrator.proposal_store.latest_revision(record.proposal_id)
    store.update('chain-session', lambda old: _change(old, 'A different question', list(old.criteria), old.steps))
    args = {'revision': proposal.revision, 'fingerprint': proposal.fingerprint, 'actor_type': 'approved_plan',
            'current_context_fingerprint': FINGERPRINT, 'current_active_head_run_id': fixture.run_id}
    approvals = OperationApprovalStore(fixture.repository.root)
    confirmation = orchestrator.proposal_store.latest_confirmation(proposal.proposal_id)
    if restart:
        from workbench.agent.orchestrator import WorkbenchOrchestrator
        from workbench.agent.session import JsonlSessionRepository
        from workbench.agent.events import AgentEventStream

        root = fixture.repository.root
        orchestrator = WorkbenchOrchestrator(JsonlSessionRepository(root), AgentEventStream(root),
                                              main_session_id="main-session")
        orchestrator.execution_mode = "auto"
        if restart == "revoked" and issued:
            approvals.revoke(approvals.existing(confirmation)["approval_id"], actor_type="user")
        if restart in {"deny", "ask"}:
            import json
            (root / "agent-permissions.json").write_text(json.dumps({restart: [{"class": "derive"}]}))
        if restart in {"context", "head"}:
            args["current_context_fingerprint" if restart == "context" else "current_active_head_run_id"] = "other"
        if restart == "wrong_grant" and issued:
            approvals.claim(approvals.existing(confirmation)["approval_id"], execution_key="different")
        if restart == "actor":
            args["actor_type"] = "session_grant"
        if restart not in {"reload", "legacy"} or not issued:
            before = approvals.existing(confirmation)
            from workbench.agent.proposals import ProposalStaleError
            with pytest.raises((PermissionError, ValueError, ProposalStaleError)):
                orchestrator.confirm_proposal(proposal.proposal_id, **args)
            assert approvals.existing(confirmation) == before
            assert orchestrator.operation_store.get(record.record_id) == record
            return
    if issued:
        grant = approvals.existing(confirmation)
        recovered = orchestrator.confirm_proposal(proposal.proposal_id, **args)
        assert recovered.record_id == record.record_id and approvals.read(recovered.execution['approval_id']) == grant
    else:
        with pytest.raises(PermissionError, match='plan changed'):
            orchestrator.confirm_proposal(proposal.proposal_id, **args)
        assert approvals.existing(confirmation) is None


def test_question_change_retry_reuses_first_intent_snapshot_after_plan_write_failure(tmp_path, monkeypatch):
    import asyncio
    from tests.test_read_only_analysis import _Fixture
    fixture = _Fixture(tmp_path)
    store = fixture.orchestrator.plan_store
    draft = _draft('old question', ['criterion'], plans.PlanStep('fit', 'Fit', ('model.genesis',)))
    store.save('chain-session', plans.approve(draft))
    registry = fixture.orchestrator.tool_registry('chain-a')
    call = {'tool_call_id': 'change', 'tool_id': 'update_plan', 'arguments': {
        'question': 'new question', 'criteria': ['criterion'],
        'steps': [{'step_id': 'fit', 'title': 'Fit', 'operation_ids': ['model.genesis']}]}}
    original = plans.PlanStore._append
    def fail(self, session_id, plan):
        raise OSError('test question plan append failure')
    monkeypatch.setattr(plans.PlanStore, '_append', fail)
    assert not asyncio.run(registry.execute(call, session_id='chain-session')).ok
    [intent] = analysis_ledger.read(fixture.project_root)
    monkeypatch.setattr(plans.PlanStore, '_append', original)
    # A later wall time must not create a different intent for the same change.
    from workbench.repository import plans as plan_storage
    monkeypatch.setattr(plan_storage, 'plan_timestamp', lambda: '2099-01-01T00:00:00.000+00:00')
    retry = asyncio.run(registry.execute(call, session_id='chain-session'))
    assert retry.ok and retry.output['saved'], retry
    assert analysis_ledger.read(fixture.project_root) == [intent]
    assert store.current('chain-session').to_dict() == intent['plan_snapshot']


def _process_increment_plan(workbench_root):
    from dataclasses import replace
    store = plans.PlanStore(Path(workbench_root))
    def increment(previous):
        import time
        time.sleep(.02)
        return replace(previous, version=previous.version + 1)
    return store.update('s', increment).version


def test_plan_mutations_serialize_across_spawned_processes(tmp_path):
    import multiprocessing
    store = plans.PlanStore(tmp_path)
    draft = _draft('q', [], plans.PlanStep('a', 'A', ('model.genesis',)))
    store.save('s', draft)
    with multiprocessing.get_context('spawn').Pool(2) as pool:
        versions = pool.map(_process_increment_plan, [str(tmp_path)] * 4)
    assert sorted(versions) == [2, 3, 4, 5]
    assert [p.version for p in store.history('s')] == [1, 2, 3, 4, 5]


def test_legacy_approval_does_not_invent_a_criteria_event(tmp_path, monkeypatch):
    root, session, store, draft, approve = _fixture(tmp_path, monkeypatch)
    store.save(session, plans.approve(draft))
    assert approve().status_code == 409
    assert analysis_ledger.read(root) == []


def test_research_intent_conflict_is_explicit_not_overwritten(tmp_path):
    draft = _draft('q', ['first'], plans.PlanStep('a', 'A', ('model.genesis',)))
    event = analysis_ledger.record_plan_event_once(tmp_path, session_id='s', event_type='criteria_fixed',
                                                  plan_snapshot=draft.to_dict())
    other = {**draft.to_dict(), 'criteria': ['changed']}
    with pytest.raises(ValueError, match='conflicts'):
        analysis_ledger.record_plan_event_once(tmp_path, session_id='s', event_type='criteria_fixed', plan_snapshot=other)
    assert analysis_ledger.read(tmp_path) == [event]


def test_plan_update_reads_latest_once_and_never_materializes_history(tmp_path, monkeypatch):
    from dataclasses import replace

    store = plans.PlanStore(tmp_path)
    draft = _draft("q", [], plans.PlanStep("a", "A", ("model.genesis",)))
    store.save("s", draft)
    path = store._path("s")
    original = path.read_bytes()
    path.write_bytes(original * 64)
    reads = []
    last = plans.PlanStore._last_row
    with monkeypatch.context() as patch:
        patch.setattr(plans.PlanStore, "_last_row", lambda self, src: reads.append(type(src)) or last(src))
        store.update("s", lambda plan: replace(plan, version=plan.version + 1), operation_record_id="receipt")
    import mmap
    assert reads == [mmap.mmap], "Read only the latest row from the locked plan generation"
    assert path.read_bytes().startswith(original * 64)
    store.update("s", lambda _: pytest.fail("receipt replay"), operation_record_id="receipt")
    fresh = _draft("new", [], draft.steps[0])
    store.save("s", fresh)
    store.update("s", lambda plan: replace(plan, version=plan.version + 1), operation_record_id="receipt")
    assert [p.version for p in store.history("s")][-3:] == [draft.version + 1, fresh.version, fresh.version + 1]


def test_plan_update_rejects_incomplete_history_before_callback(tmp_path):
    store = plans.PlanStore(tmp_path)
    store.save("s", _draft("q", [], plans.PlanStep("a", "A", ("model.genesis",))))
    path = store._path("s")
    incomplete = path.read_bytes().rstrip()
    path.write_bytes(incomplete)
    with pytest.raises(plans.PlanError, match="incomplete"):
        store.update("s", lambda _: pytest.fail("No intent before tail validation"))
    assert path.read_bytes() == incomplete
