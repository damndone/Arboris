"""Recover malformed proposals without running a hidden form or losing the failure budget."""
import asyncio
import json

from tests.test_agent_context_tools import _make_orchestrator
from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_agent_tool_contract_recovery import _request
from tests.test_progressive_disclosure import exchange, replies
from tests.test_research_preparation import CONTRACT, offered, request, selected
from workbench.agent.progressive import workflow_form_conflict
from workbench.agent.tools import MAX_VALIDATION_DETAIL_CHARS, MAX_VALIDATION_ERRORS
from workbench.http.agent_operation_routes import _run_read_only_proposal


def test_prepared_step_mixed_with_a_new_request_keeps_the_refusal_and_names_the_conflict(tmp_path, monkeypatch):
    for index, args in enumerate(({"source": {}, "intent": {}}, _request())):
        root, address, _ = selected(tmp_path / str(index))
        sent, _, _, _ = exchange(root, monkeypatch, [(CONTRACT, request(address))],
                                 [("run_operation", dict(args, plan_step_id="private_step_name"))])
        result = replies(sent[-1])[-1]
        assert result["error"] == "tool_not_offered" and not result["output"]
        message = result["error_details"][0]["message"]
        assert "omit plan_step_id" in message and "private_step_name" not in message, (
            "Name the incompatible reference without revealing its value or running either form")


def test_only_conflicting_enabled_forms_are_argument_errors(tmp_path, monkeypatch):
    root, address, _ = selected(tmp_path)
    args = _request()
    mixed = {"source": {"run_id": address["run_id"], "node_ref": address["node_id"]},
             "operation_id": args["operation_id"], "changes": args["changes"]}
    call = [("run_operation", mixed)]
    sent, registry, _, repo = exchange(root, monkeypatch, [(CONTRACT, request(address))], call, call,
                                       [("run_operation", dict(mixed, request_ref="unverified"))])
    schema = offered(sent[1])["run_operation"]["parameters"]
    form, = [b for b in schema["oneOf"] if "changes" in b["properties"]]
    starter = offered(sent[0])["run_operation"]["parameters"]
    assert set(starter["properties"]) == {"source", "intent"}
    assert len(schema["oneOf"]) == 4 and starter["oneOf"][0] in schema["oneOf"]
    assert schema["properties"]["operation_id"]["enum"] == ["operation.multi_step"]
    assert all(t["tools"][:-1] == sent[0]["tools"][:-1] for t in sent)
    assert all(t["tools"] == sent[1]["tools"] for t in sent[1:]), "A refusal must not change the inspected forms"
    for response in sent[2:4]:
        error = replies(response)[-1]
        assert error["error"] == "invalid_tool_arguments" and not error["output"]
        assert "bounded_recovery" not in error, "Only executed failures and policy decisions spend attempts"
        detail = error["error_details"][0]
        assert set(detail["missing_fields"]) == set(form["required"]) - mixed.keys()
        assert detail["unexpected_fields"] == ["source"] and address["run_id"] not in json.dumps(detail)
    assert replies(sent[3])[-1]["refused_before_this_turn"] == 2
    assert replies(sent[4])[-1]["error"] == "tool_not_offered"
    tools = registry.descriptors()
    assert workflow_form_conflict(mixed, tools, {"allowed_operations": []}) is None
    assert workflow_form_conflict(dict(mixed, operation_version="unknown"), tools, {}) is None
    failures = [e for e in repo.get_branch("chain") if e.entry_type == "analysis_step_failure"]
    assert len(failures) == 1, "Do not reclassify unavailable references"
    other, _, _ = selected(tmp_path / "inactive")
    assert replies(exchange(other, monkeypatch, call)[0][-1])[-1]["error"] == "tool_not_offered"


def test_required_step_fields_are_located_together_only_with_contract_access(panel_seed):
    provider, run = panel_seed
    index = run / "node_index.json"
    index.write_text(json.dumps({**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}}))
    orchestrator = _make_orchestrator(provider.project_root, context_provider=provider)
    orchestrator.execution_policy = "proposal_only"
    orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        provider.project_root, orchestrator, proposal, actor)
    registry = orchestrator.tool_registry("chain-a")
    args = _request()
    args["target"]["artifact_id"] = "cleaned_dataset"
    args["target"]["run_id"] = args["preconditions"]["active_head_run_id"] = run.name
    step = {"operation_id": "test.chi_square"}
    args["changes"]["steps"] = [
        dict(step, step_id="first", spec={"input_mode": "frame"}),
        dict(step, step_id="second", spec={"input_mode": None}),
        dict(step, step_id="placed", spec={"columns": ["x", "y"]}),
        dict(step, step_id="other", spec={"column_bindings": {"columns": ["x", "y"]}, "private_label": True})]

    def submit(*readers):
        return asyncio.run(registry.execute({"tool_id": "run_operation", "arguments": args},
            session_id="chain-session", metadata={"request_tool_names": ["run_operation", *readers]}))

    refused = submit("inspect_operation_contract")
    assert refused.error == "OperationValidationError" and not refused.output, refused.error_details
    first, *issues = refused.error_details
    assert first["rejected_step_operation_id"] == step["operation_id"]
    assert [x["path"] for x in issues] == ["changes.steps.0.spec", "changes.steps.1.spec"]
    assert all(x["missing_fields"] == ["column_bindings"] for x in issues)
    assert "private_label" not in json.dumps(issues), "Return required fields only for follow-on steps"
    assert len(refused.error_details) <= MAX_VALIDATION_ERRORS
    assert all(len(json.dumps(d)) <= MAX_VALIDATION_DETAIL_CHARS for d in refused.error_details)
    hidden = submit()
    assert hidden.error == refused.error and hidden.error_details == [{"message": first["message"]}]
