"""A bad operation envelope should give enough information for a single read-only inspection."""
import asyncio
import json

import pytest

from tests.test_agent_context_tools import _make_orchestrator
from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_agent_tool_contract_recovery import _request
from tests.test_egress import REMOTE
from workbench.agent.initial_plan_facts import initial_plan_facts
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.operations import OperationRegistry, normalize_operation_target
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.tools import MAX_VALIDATION_DETAIL_CHARS, MAX_VALIDATION_ERRORS
from workbench.egress import egress_project
from workbench.http.agent_operation_routes import _run_read_only_proposal
from workbench.llm.client import _chat_request_payload


def registry_for(project):
    ops = OperationRegistry()
    def no_write(*_):
        raise AssertionError("no proposal or workflow may run")
    return build_chain_tool_registry(
        context_tools=NodeOperationContextProvider(project).tool_definitions(chain_id="chain-a", session_id="s"),
        proposal_tool_schema=ops.proposal_tool_schema, update_plan=no_write, run_operation=no_write,
        plan_analysis=no_write, inspect_analysis_completion=no_write,
        normalize_target=lambda args: normalize_operation_target(ops, args))


def bad_call():
    return {**_request(), "operation_id": "statistical.explore", "preconditions": {"question": "Check groups."},
            "target": {"source": {"run_id": "run-a", "node_id": "stage:cleaned", "artifact_id": "cleaned_dataset"}},
            "changes": {"by": ["group"], "metrics": ["count"], "summarize": "value"}}


def test_rejected_submission_explains_all_three_independent_repairs(tmp_path):
    registry = registry_for(tmp_path)
    args = bad_call()
    result = asyncio.run(registry.execute({"tool_id": "run_operation", "arguments": args}, session_id="s"))
    assert result.error == "invalid_tool_arguments" and result.output is None
    details = result.error_details
    assert len(details) <= MAX_VALIDATION_ERRORS
    for path, fields in [("target", {"node_ref", "run_id"}),
                         ("preconditions", {"active_head_run_id", "context_fingerprint", "context_version", "owner_resolution"})]:
        issue, = [d for d in details if d["path"] == path and d["constraint"] == "required"]
        assert set(issue["missing_fields"]) == fields
    unsupported = {p for d in details for p in d.get("unexpected_paths", [])}
    assert {"arguments.target.source", "arguments.preconditions.question"} <= unsupported
    step, = [d for d in details if d["path"] == "changes.steps.0.spec"]
    assert step["missing_fields"] == ["operation"]
    assert set(step["unexpected_fields"]) == {"by", "metrics", "summarize"}
    hint = details[0]["retry_hint"]
    assert hint["arguments_patch"] == {"operation_id": "operation.multi_step", "step_operation_ids": ["statistical.explore"]}
    assert "arguments" not in hint
    assert "inspect_operation_contract" == hint["tool_id"]


def test_reader_absent_from_request_is_not_offered_as_the_next_action(tmp_path):
    registry = registry_for(tmp_path)
    result = asyncio.run(registry.execute({"tool_id": "run_operation", "arguments": bad_call()}, session_id="s",
                                         metadata={"request_tool_names": ["run_operation"]}))
    assert result.error == "invalid_tool_arguments"
    assert not any("retry_hint" in d for d in result.error_details)


def test_other_registered_step_reads_real_contract_only_for_matching_admitted_source(panel_seed):
    from tests.test_egress import REMOTE
    from workbench.egress import EgressPolicy, egress_project, save_policy
    from workbench.llm.client import _chat_request_payload
    from workbench.agent.initial_plan_facts import initial_plan_facts

    provider, run = panel_seed
    tmp_path = provider.project_root
    registry = registry_for(tmp_path)
    args = {**bad_call(), "operation_id": "data.subset", "changes": {"not_a_field": ["x"]}}
    args["target"]["source"]["run_id"] = run.name
    index = run / "node_index.json"
    index.write_text(json.dumps({**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}}))
    facts = initial_plan_facts(provider, owner_run_id=run.name, active_head_run_id=run.name)
    packet = {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps({
        "context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})}
    def execute(name, arguments):
        return asyncio.run(registry.execute({"tool_id": name, "arguments": arguments}, session_id="s"))
    def wire(extra=()):
        result = execute("run_operation", args)
        msgs = [{"role": "user", "content": "Inspect the selected table."}, packet, *extra,
                {"role": "assistant", "tool_calls": [{"id": "a", "type": "function", "function": {
                    "name": "run_operation", "arguments": json.dumps(args)}}]},
                {"role": "tool", "tool_call_id": "a", "content": json.dumps(result.to_payload())}]
        with egress_project(tmp_path):
            sent = _chat_request_payload(msgs, REMOTE, [{"type": "function", "function": {"name": "inspect_operation_contract"}}])
        return json.loads(sent["messages"][-1]["content"])["error_details"][0]["retry_hint"]
    hint = wire()
    read = execute(hint["tool_id"], hint["arguments"])
    assert read.ok and list(read.output["contract"]["step_vocabulary"]["step_operations"]) == ["data.subset"]
    assert "arguments" not in wire([{"role": "user", "content": "Use another source."}])
    assert "arguments" not in wire([packet])
    facts["refit_read_scope"] = {"run_id": run.name, "active_head_run_id": "original", "node_id": "model:ols_1"}
    original_packet = packet["content"]
    packet["content"] = json.dumps({"context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})
    assert "arguments" not in wire()
    packet["content"] = original_packet
    args["target"]["source"]["node_ref"] = "model:other"
    assert "arguments" not in wire()
    del args["target"]["source"]["node_ref"]
    save_policy(tmp_path, EgressPolicy(providers={REMOTE.provider_id: frozenset({"workbench_state"})}))
    assert "arguments" not in wire()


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
