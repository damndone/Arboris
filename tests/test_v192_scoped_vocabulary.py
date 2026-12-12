"""Live step lookups publish the same fields without expanding unrelated schemas."""
import asyncio

from tests.test_agent_context_tools import _write_project_run
from tests.test_v192_agent_request_projection import setup
from workbench.agent.context_tools_support.node_tools import _step_vocabulary_view
from workbench.agent.workflow_contract_parts.contracts import StepSpecContract
from workbench.agent.workflow_contract_parts.signature import published_step_signature, step_signature
from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS, workflow_step_vocabulary


def test_selected_step_and_index_match_full_publication(tmp_path, monkeypatch):
    _write_project_run(tmp_path)
    _, tools, _ = setup(tmp_path, monkeypatch)
    full = workflow_step_vocabulary()
    name = "test.evidence"
    calls = []
    original = StepSpecContract.to_payload

    def record(contract):
        calls.append(contract)
        return original(contract)

    monkeypatch.setattr(StepSpecContract, "to_payload", record)
    for operation, requested, expected in [
        ("operation.multi_step", [], []),
        ("operation.multi_step", [name, "future.step", name], [name]),
        (name, [], [name]),
    ]:
        calls.clear()
        args = {"run_id": "run-a", "node_id": "model:ols_1", "active_head_run_id": "run-a",
                "operation_id": operation, "step_operation_ids": requested}
        call = {"tool_call_id": "query", "tool_id": "inspect_operation_contract", "arguments": args}
        result = asyncio.run(tools.execute(call, session_id="chain"))
        assert result.ok, result
        view = result.output["contract"]["step_vocabulary"]
        assert view == _step_vocabulary_view(full, requested or expected)
        assert calls == [WORKFLOW_STEP_SPEC_CONTRACTS[k] for k in expected], "Build only requested step payloads"
    calls.clear()
    assert published_step_signature(name) == step_signature(full["step_operations"][name])
    assert published_step_signature("future.step") is None
    assert calls == [WORKFLOW_STEP_SPEC_CONTRACTS[name]]
