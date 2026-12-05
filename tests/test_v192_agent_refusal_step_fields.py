"""An admitted schema read can recover the exact step after semantic field rejection."""
import asyncio
import json

import pytest

from tests.test_agent_context_tools import _make_orchestrator
from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_agent_tool_contract_recovery import _request
from tests.test_egress import REMOTE
from workbench.agent.initial_plan_facts import initial_plan_facts
from workbench.agent.tools import MAX_VALIDATION_DETAIL_CHARS
from workbench.http.agent_operation_routes import _run_read_only_proposal
from workbench.egress import egress_project
from workbench.llm.client import _chat_request_payload


@pytest.mark.parametrize("operation,changes", [
    ("statistical.explore", {"by": ["group", "period"], "summarize": "value", "metrics": ["count"]}),
    ("data.subset", {"columns": ["x"], "wrong_field": True}),
])
def test_rejected_step_fields_offer_one_callable_lookup_within_recovery(panel_seed, operation, changes):
    provider, run = panel_seed
    index = run / "node_index.json"
    index.write_text(json.dumps({**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}}))
    orchestrator = _make_orchestrator(provider.project_root, context_provider=provider)
    orchestrator.execution_policy = "proposal_only"
    orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        provider.project_root, orchestrator, proposal, actor)
    registry = orchestrator.tool_registry("chain-a")
    args = {**_request(), "operation_id": operation, "changes": changes,
            "target": {"run_id": run.name, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"}}
    args["preconditions"]["active_head_run_id"] = run.name
    reader = "inspect_operation_contract"

    def execute(tool, arguments, **scope):
        return asyncio.run(registry.execute({"tool_id": tool, "arguments": arguments}, session_id="chain-session", metadata=scope))

    result = execute("run_operation", args)
    assert result.error == "OperationValidationError" and result.output is None
    unavailable = execute("run_operation", args, request_tool_names=["run_operation"])
    assert unavailable.error == result.error and "rejected_step_operation_id" not in unavailable.error_details[0]
    denied = execute("run_operation", args, allowed_operations=[])
    assert denied.error == "PermissionError" and not denied.error_details

    facts = initial_plan_facts(provider, owner_run_id=run.name, active_head_run_id=run.name)
    messages = [{"role": "user", "content": "Inspect this table."},
                {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps(
                    {"context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})},
                {"role": "assistant", "tool_calls": [{"id": "a", "type": "function", "function":
                    {"name": "run_operation", "arguments": json.dumps(args)}}]}]

    def wire(exhausted, offered=reader):
        recovery = None if exhausted is None else {"attempts": 2 if exhausted else 1, "limit": 2, "exhausted": exhausted}
        receipt = {**result.to_payload(), **({} if recovery is None else {"bounded_recovery": recovery})}
        with egress_project(provider.project_root):
            packet = _chat_request_payload([*messages, {"role": "tool", "tool_call_id": "a",
                "content": json.dumps(receipt)}], REMOTE, [{"type": "function", "function": {"name": offered}}])
        sent = json.loads(packet["messages"][-1]["content"])
        assert sent.get("bounded_recovery") == recovery
        return sent["error_details"][0]

    detail = wire(False)
    assert wire(None) == detail
    assert len(json.dumps(detail)) <= MAX_VALIDATION_DETAIL_CHARS
    if operation == "statistical.explore":
        fields = detail["step_field_help"]
        assert "tabulate" in fields["operation"]
        assert "column" in fields["selected_columns"]
        assert "options.group_by" in fields["options"]
        assert "operator" in fields["filters"]
        steps = [{"step_id": f"period_{period}", "operation_id": operation, "spec": {
            "operation": "summarize", "selected_columns": ["dose"], "options": {"group_by": "site"},
            "filters": [{"column": "quarter", "operator": "eq", "value": period}]}} for period in (0, 1)]
        corrected = execute("run_operation", {**args, "operation_id": "operation.multi_step", "changes": {"steps": steps}})
        assert corrected.ok and corrected.output["requires_confirmation"]
        proposal = corrected.output["proposal"]
        assert proposal["status"] == "pending" and proposal["changes"]["steps"] == steps
    hint = detail["retry_hint"]
    assert hint["tool_id"] == reader
    read = execute(reader, hint["arguments"])
    assert read.ok and list(read.output["contract"]["step_vocabulary"]["step_operations"]) == [operation]
    for unoffered in (wire(True), wire(False, offered="run_operation")):
        assert "retry_hint" not in unoffered and "step_field_help" not in unoffered
