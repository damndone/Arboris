"""Incomplete final drafts recover within the same durable command and budget."""

import pytest

from tests.operation_request_fixtures import async_test
from tests.test_agent_core_restart import setup, ProcessLost
from workbench.agent.model import ModelStreamEvent


def partial():
    return {'status': 'partial', 'missing': ['report:registered_nonempty'],
            'recovery_action': 'inspect_and_repair', 'scientific_validity': 'not_certified'}


class DraftAdapter:
    def __init__(self, *, lose=False):
        self.requests = []
        self.lose = lose

    async def stream(self, request):
        self.requests.append(request)
        if self.lose and len(self.requests) == 2:
            raise ProcessLost()
        yield ModelStreamEvent.text_delta(request.request_id, 'The analysis is saved.')
        yield ModelStreamEvent.done(request.request_id)


def test_recovery_uses_one_typed_snapshot_across_restarts_and_later_commands(tmp_path, monkeypatch):
    from workbench.agent.recovery import prepare_completion_recovery
    from workbench.canonical import sha256_canonical

    core, _, repo = setup(tmp_path, DraftAdapter())
    core._user_text = "Please finish the analysis."
    core._active_command_id = "first"
    entry = repo.append(core.session_id, "message", {"role": "assistant", "content": "Draft."})
    result = dict(partial(), recovery_scope="focused_evidence", recovery_question_sha256=sha256_canonical(core._user_text))
    payload = {"stop_reason": "stop", "completion_check": result}
    original = repo.get_branch
    reads = []

    def observed(*args, **kwargs):
        reads.append(kwargs.get("payload_entry_types"))
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "get_branch", observed)
    assert prepare_completion_recovery(core, payload, entry)
    assert reads == [frozenset({"custom_message"})], "Read only structured recovery entries once per decision"
    assert prepare_completion_recovery(core, payload, entry)
    core._active_command_id = "second"
    assert not prepare_completion_recovery(core, payload, entry)
    result.update(recovery_scope="plan_steps")
    assert not prepare_completion_recovery(core, payload, entry)
    result.update(missing=["estimate:verified"])
    assert prepare_completion_recovery(core, payload, entry)
    assert len([e for e in original(core.session_id) if e.entry_type == "custom_message"]) == 2


@async_test
async def test_partial_final_retries_without_user_nudge_and_preserves_original_budget(tmp_path):
    adapter = DraftAdapter(); core, store, repo = setup(tmp_path, adapter)
    core.completion_check = lambda: partial() if len(adapter.requests) == 1 else {
        'status': 'requirements_met', 'missing': [], 'scientific_validity': 'not_certified'}
    await core.prompt('请完成分析和报告', budget={'max_steps': 4, 'timeout_s': 30})
    assert len(adapter.requests) == 2
    assert any(m.get('name') == 'workbench_completion_recovery' for m in adapter.requests[-1].messages)
    assert len([e for e in repo.get_branch('session-a') if e.payload.get('role') == 'user']) == 1
    assert not store.list_active()
    from workbench.http.agent_route_projection import _messages
    stops = [(m['stop_reason'], m['content']) for m in _messages(repo, 'session-a') if m['role'] == 'assistant']
    assert [reason for reason, _ in stops] == ['revised', 'stop']
    corrections = [e for e in repo.get_branch('session-a') if e.payload.get('message_type') == 'completion_recovery']
    assert len(corrections) == 1 and len(corrections[0].payload['content']) <= 6000


@async_test
async def test_an_unchanged_gap_is_corrected_once_and_never_claims_success(tmp_path):
    """User decision 2026-12-13: the same missing requirements are sent back once per analysis request."""
    adapter = DraftAdapter(); core, _, repo = setup(tmp_path, adapter)
    core.completion_check = partial
    answer = await core.prompt('请完成分析和报告', budget={'max_steps': 6, 'timeout_s': 30})
    assert len(adapter.requests) == 2
    from tests.agent_reply_view import unverified
    assert '部分完成' not in answer and unverified(repo, 'session-a')
    assert len([e for e in repo.get_branch('session-a') if e.payload.get('message_type') == 'completion_recovery']) == 1


@async_test
async def test_restart_keeps_completion_recovery_count_and_never_resets_budget(tmp_path):
    adapter = DraftAdapter(lose=True); core, store, repo = setup(tmp_path, adapter)
    core.completion_check = partial
    with pytest.raises(ProcessLost):
        await core.prompt('请完成分析和报告', budget={'max_steps': 5, 'timeout_s': 30})
    [turn] = store.list_active()
    assert turn.steps_used == 2
    adapter2 = DraftAdapter(); resumed, fresh, repository = setup(tmp_path, adapter2, create=False)
    resumed.completion_check = partial
    await resumed.resume(turn.turn_id)
    assert len(adapter2.requests) == 1
    assert fresh.get(turn.turn_id).steps_used == 3
    assert len([e for e in repository.get_branch('session-a') if e.payload.get('message_type') == 'completion_recovery']) == 1


@pytest.mark.parametrize('question', ['解释这个系数', 'What does this standard error mean?',
                                    '停止分析', 'Stop the analysis', '请暂停'])
@async_test
async def test_recovery_does_not_hijack_a_new_question_or_stop_request(tmp_path, question):
    from workbench.canonical import sha256_canonical
    adapter = DraftAdapter(); core, _, repo = setup(tmp_path, adapter)
    core.completion_check = lambda: {**partial(),
        'recovery_question_sha256': sha256_canonical('请完成原分析和报告')}
    await core.prompt(question, budget={'max_steps': 5, 'timeout_s': 30})
    assert len(adapter.requests) == 1
    assert not any(e.payload.get('message_type') == 'completion_recovery'
                   for e in repo.get_branch('session-a'))


@pytest.mark.parametrize('question', ['请完成原分析和报告', '继续分析', 'Continue the analysis'])
@async_test
async def test_recovery_accepts_the_original_question_or_explicit_continuation(tmp_path, question):
    from workbench.canonical import sha256_canonical
    adapter = DraftAdapter(); core, _, _ = setup(tmp_path, adapter)
    core.completion_check = lambda: {**partial(),
        'recovery_question_sha256': sha256_canonical('请完成原分析和报告')}
    await core.prompt(question, budget={'max_steps': 5, 'timeout_s': 30})
    assert len(adapter.requests) == 2


@pytest.mark.parametrize('stop_reason,missing,action', [
    ('proposal_ready', ['report:registered_nonempty'], 'inspect_and_repair'),
    ('stop', ['iv:diagnostics:ar_empty'], None)])
def test_recovery_never_overrides_approval_or_scientific_failures(tmp_path, stop_reason, missing, action):
    from types import SimpleNamespace
    from workbench.agent.recovery import prepare_completion_recovery
    adapter = DraftAdapter(); core, _, repo = setup(tmp_path, adapter)
    core._has_step_left = lambda: True
    assert not prepare_completion_recovery(core, {'stop_reason': stop_reason,
        'completion_check': {**partial(), 'missing': missing, 'recovery_action': action}},
        SimpleNamespace(entry_id='not-a-repair'))
    assert not any(e.payload.get('message_type') == 'completion_recovery'
                   for e in repo.get_branch('session-a'))
