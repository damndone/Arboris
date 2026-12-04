"""A partial delivery check no longer rewrites the reply (user decision 2026-12-04).

Notices used to stack inside replies and delete sentences; the check now travels beside the reply and only the
literal completion markers are qualified. A continuation still answers in the language of the last request.
"""
import asyncio

from tests.test_agent_core_restart import setup
from workbench.agent.model import ModelStreamEvent

PARTIAL = {'status': 'partial', 'missing': ['report:registered_nonempty'], 'scope': 'analysis'}
REPLY = '分析完成。\n\n已执行 IV 拟合，结果尚不能支持摘要中的因果表述。\n诊断显示工具变量较弱，需要稳健推断。'


class ReplyAdapter:
    async def stream(self, request):
        yield ModelStreamEvent.text_delta(request.request_id, REPLY)
        yield ModelStreamEvent.done(request.request_id)


def _last_reply(repository):
    entries = [e for e in repository.get_branch('session-a') if e.entry_type in {'message', 'analysis_candidate'}
               and e.payload.get('role') == 'assistant']
    return entries[-1].payload


def test_a_partial_check_keeps_the_reply_and_travels_beside_it(tmp_path):
    async def scenario():
        core, _, repository = setup(tmp_path, ReplyAdapter())
        core.completion_check = lambda: dict(PARTIAL)
        await core.prompt('请估计密度对租金的影响。', budget={'max_steps': 2, 'timeout_s': 30})
        return _last_reply(repository)
    payload = asyncio.run(scenario())
    assert payload['content'].startswith('交付状态待核验。')
    assert payload['content'].removeprefix('交付状态待核验。') == REPLY.removeprefix('分析完成。')
    assert '部分完成' not in payload['content'] and '下一步' not in payload['content']
    assert payload['completion_check']['status'] == 'partial'


class Adapter:
    async def stream(self, request):
        yield ModelStreamEvent.text_delta(request.request_id, '中期结果如下。')
        yield ModelStreamEvent.done(request.request_id)


def test_a_continuation_answers_in_the_language_of_the_last_request(tmp_path):
    async def scenario():
        core, _, repository = setup(tmp_path, Adapter())
        await core.prompt('请估计密度对租金的影响。', budget={'max_steps': 2, 'timeout_s': 30})
        repository.append('session-a', 'custom_message', {'message_type': 'agent_continuation', 'audience': 'model',
            'model_role': 'user', 'name': 'workbench_continuation', 'content': 'Workbench: the person confirmed your proposal.'})
        await core.continue_(budget={'max_steps': 2, 'timeout_s': 30})
        assert core._user_text == '请估计密度对租金的影响。'
    asyncio.run(scenario())
