"""Track a refusal from the failed operation to the delivered explanation."""

from __future__ import annotations


import pytest

from tests.operation_request_fixtures import call_tool, tool_definition
from workbench.agent.completion_method_choice import _unexplained_departures, _unmatched_reason
from workbench.agent.tools import ToolRegistry, ToolVisibleError
from workbench.agent.workflow_contract_parts.validation import validate_model_genesis_spec
from workbench.contracts.common.errors import OperationValidationError
from workbench.model_terms import ModelTermError, validate_branch_terms
from workbench.refusals import MAX_CHOICES, refusal_action, refusal_fix, refuse


ADVICE = {"outcome": "rent", "candidates": [{"family": "ols"}]}


def _multi_step(family="survival_cox", branch="main"):
    step = {"step_id": "fit", "operation_id": "model.genesis",
            "spec": {"model_family": family, "branches": [{"branch_id": branch, "outcome": "rent"}]}}
    return {"operation_id": "operation.multi_step", "changes": {"steps": [step]}}, [step]


def test_a_branch_without_an_id_is_left_to_schema_validation():
    arguments, steps = _multi_step()
    steps[0]["spec"]["branches"][0].pop("branch_id")
    assert _unexplained_departures(arguments, steps, ADVICE, []) is None
    assert "branch_id None" not in _unmatched_reason(("fit", "main"), steps, ADVICE)


def test_a_reason_naming_a_branch_without_an_id_lists_the_fits_that_carry_one():
    arguments, steps = _multi_step()
    steps[0]["spec"]["branches"][0].pop("branch_id")
    message = _unmatched_reason(("fit", "ols_quadratic"), steps, ADVICE)
    assert "Fits of that outcome here: none" in message


def test_a_quadratic_branch_without_predictors_names_the_column_to_send():
    spec = {"model_family": "ols",
            "branches": [{"branch_id": "ols_quadratic", "outcome": "rent",
                          "polynomials": [{"column": "density", "degree": 2}]}]}
    with pytest.raises(OperationValidationError) as error:
        validate_model_genesis_spec(spec)
    assert "requires predictors" in str(error.value)
    assert "must be among them: density" in str(error.value)


def test_a_polynomial_entry_without_a_degree_names_the_entry_to_send():
    branch = {"outcome": "rent", "predictors": ["density"],
              "polynomials": [{"column": "density"}]}
    with pytest.raises(ModelTermError) as error:
        validate_branch_terms(branch)
    assert '"degree": 2' in str(error.value)


def test_a_report_step_without_a_receipt_names_both_ways_forward(tmp_path):
    """dev18-ask v192 c55f22be (2026-12-04): `Required report step X has no completed receipt.` was the whole
    message 74 times, naming no repair and no completed step, so the Agent recomposed the report and lost turns."""

    from workbench.agent.workflow_runtime_parts.reports import _required_result_refs

    draft = type('Draft', (), {'target': {'run_id': 'run-1'}, 'steps': []})()
    with pytest.raises(Exception) as error:
        _required_result_refs(tmp_path, draft, {'explore': object(), 'fit': object()}, ['describe_panel'])
    message = str(error.value)
    assert 'describe_panel' in message and 'has no completed receipt' in message
    assert 'run describe_panel with the report step after it' in message
    assert 'cite the steps that did complete (explore, fit)' in message


def test_the_chain_protocol_says_a_rendered_report_is_not_a_result():
    """collinear.open.1 and leverage.open.2 read .html/.txt/.xlsx reports six times and were refused each time.
    The project-scope protocol forbade reading a report file; the selected-chain protocol, which these runs use,
    only forbade raw rows, paths and title inference, so the Agent had nothing to recognise the boundary by."""

    from workbench.agent.protocol import CHAIN_AGENT_PROTOCOL, MAIN_AGENT_PROTOCOL

    assert "A rendered report (.html, .txt, .xlsx, .pdf) is not a result" in CHAIN_AGENT_PROTOCOL
    assert "read those results instead of the report file" in CHAIN_AGENT_PROTOCOL
    assert "read a report file" in MAIN_AGENT_PROTOCOL


def test_a_missing_node_identity_points_at_the_reader_that_holds_it():
    """Across 107 recorded tapes, 32 refusals were a bare "'op_node_id' is a required property" or
    "'operation_record_id' is a required property" with no repair; the address hint covered only target and
    preconditions."""

    from workbench.agent.tools import validation_details

    schema = {"type": "object", "required": ["op_node_id", "operation_record_id"], "properties": {
        "op_node_id": {"type": "string"}, "operation_record_id": {"type": "string"}}}
    details = validation_details(schema, {}, address_readers=("inspect_node_context", "inspect_data_schema"))
    hints = [detail.get("retry_hint") for detail in details]
    assert any(hint and "inspected_address" in hint for hint in hints)
    assert all(hint for hint in hints if hint is not None)


def test_a_rerun_operation_inside_a_workflow_step_is_named_as_its_own_call():
    """101 refusals in three runs: "'model.rerun' is not one of ['categorical.cramers_v', ...]" named a
    hundred operations the model had already read and not the one call that reruns a model node."""

    from workbench.agent.tools import validation_details

    step = {"type": "object", "properties": {"operation_id": {"type": "string",
                                                            "enum": ["data.aggregate", "data.dedupe"]},
                                            "spec": {"type": "object"}},
            "required": ["operation_id"], "additionalProperties": False}
    schema = {"type": "object", "required": ["operation_id", "changes"], "additionalProperties": False,
              "properties": {"operation_id": {"const": "operation.multi_step"},
                             "changes": {"type": "object", "required": ["steps"],
                                         "properties": {"steps": {"type": "array", "items": step}}}}}
    arguments = {"operation_id": "operation.multi_step", "changes": {"steps": [
        {"operation_id": "data.aggregate"}, {"operation_id": "model.rerun"}]}}

    details = validation_details(schema, arguments)

    [detail] = [item for item in details if item.get("path") == "changes.steps.1.operation_id"]
    assert "not a workflow step" in detail["retry_hint"]
    assert "operation_id=model.rerun" in detail["retry_hint"]


def test_a_stale_chain_head_reaches_the_model_with_its_repair(tmp_path):
    """924 refusals across 26 recorded runs were the bare word ChainHeadConflict: chains.py explained the
    mismatch, and the dispatcher dropped the explanation because the class was not an input fault."""

    from workbench.agent.chains import ChainHeadConflict, ChainStore
    from workbench.agent.tools import _is_agent_input_fault

    store = ChainStore(tmp_path / "workbench")
    store.create_root(chain_id="chain-a", run_family_id="family", active_head_run_id="run-b",
                      agent_session_id="session")
    with pytest.raises(ChainHeadConflict) as error:
        store.resolve_active_head("chain-a", requested_active_head_run_id="run-a")

    message = str(error.value)
    assert "expected run-b, received run-a" in message
    assert "inspect_node_context" in message and "active_head_run_id run-b" in message
    assert _is_agent_input_fault(error.value) is True


ADDRESS = {"target": {"run_id": "20261207_022639_732737_3302bfdc", "node_ref": "model:ols_1"},
           "preconditions": {"active_head_run_id": "20261207_022639_732737_3302bfdc",
                             "context_version": "nocv1", "context_fingerprint": "nocv1:c9aa7775",
                             "owner_resolution": "local"}}


def test_a_missing_address_field_hint_prints_the_values_the_read_returned():
    """The hint said where to copy from; the values were already in the reader's own result, so print them
    rather than make the model find them in a bounded payload. Nothing is applied, only shown."""

    from workbench.agent.tools import validation_details

    fields = ("owner_run_id", "op_node_id", "active_head_run_id", "context_version", "context_fingerprint",
              "owner_resolution")
    schema = {"type": "object", "required": list(fields), "properties": {key: {"type": "string"} for key in fields}}
    [detail] = [item for item in validation_details(schema, {}, address_readers=("inspect_node_context",),
                                                   address_snapshot=ADDRESS)
                if item.get("retry_hint")]

    hint = detail["retry_hint"]
    assert "inspect_node_context" in hint and "resubmit" in hint
    assert "20261207_022639_732737_3302bfdc" in hint
    assert "nocv1:c9aa7775" in hint and "local" in hint


def test_a_missing_target_hint_prints_its_run_and_node():
    from workbench.agent.tools import validation_details

    schema = {"type": "object", "required": ["target"], "properties": {"target": {"type": "object"}}}
    [detail] = validation_details(schema, {}, address_readers=("inspect_data_schema",), address_snapshot=ADDRESS)

    assert "model:ols_1" in detail["retry_hint"] and "20261207_022639_732737_3302bfdc" in detail["retry_hint"]


def test_a_receipt_only_hint_prints_no_address_values():
    from workbench.agent.tools import validation_details

    schema = {"type": "object", "required": ["operation_record_id"], "properties": {"operation_record_id": {"type": "string"}}}
    [detail] = validation_details(schema, {}, address_readers=("inspect_node_context",), address_snapshot=ADDRESS)

    assert "inspect_completed_operations" in detail["retry_hint"]
    assert "In that result they are" not in detail["retry_hint"]


def test_a_refusal_carries_exactly_one_next_action():
    error = refuse(ToolVisibleError, "artifact not declared", field="artifact_id", choices=["a", "b", "a"])
    assert str(error) == "artifact not declared"
    assert refusal_fix(error) == {"field": "artifact_id", "choices": ["a", "b"]}
    with pytest.raises(TypeError):
        refuse(ToolVisibleError, "two actions", corrected_arguments={}, request_ref="r")
    with pytest.raises(TypeError):
        refuse(ToolVisibleError, "no action")
    with pytest.raises(TypeError):
        refuse(ToolVisibleError, "choices without a field", choices=["a"])
    with pytest.raises(TypeError):
        refuse(ToolVisibleError, "no choice to make", field="f", choices=[])
    with pytest.raises(TypeError):
        refuse(ToolVisibleError, "a call without arguments", next_call={"tool_id": "read_reports"})


def test_choices_may_be_objects_and_repeat_only_once():
    targets = [{"run_id": "r", "node_ref": "stage:raw"}, {"run_id": "r", "node_ref": "stage:cleaned"},
               {"node_ref": "stage:raw", "run_id": "r"}]
    assert refusal_fix(refuse(ToolVisibleError, "m", field="target", choices=targets))["choices"] == targets[:2]


def test_long_choice_lists_say_how_many_were_left_out():
    fix = refusal_fix(refuse(ToolVisibleError, "m", field="f", choices=[str(i) for i in range(MAX_CHOICES + 5)]))
    assert len(fix["choices"]) == MAX_CHOICES and fix["choices_omitted"] == 5


def test_a_refusal_raised_again_keeps_the_action_of_the_refusal_it_wraps():
    inner = refuse(OperationValidationError, "unknown step", field="changes.steps[0].depends_on", choices=["fit"])
    try:
        try:
            raise inner
        except OperationValidationError as exc:
            raise OperationValidationError(f"{exc} more context") from exc
    except OperationValidationError as outer:
        assert refusal_fix(outer)["choices"] == ["fit"]
    assert refusal_fix(ValueError("plain")) == {}


@pytest.mark.parametrize("detail, action", [
    ({"message": "m", "corrected_changes": {}}, "resend"), ({"message": "m", "request_ref": "r"}, "resend"),
    ({"message": "m", "next_call": {"tool_id": "t", "arguments": {}}}, "call"),
    ({"message": "m", "choices": ["a"], "field": "f"}, "choose"), ({"message": "m", "decide": "d"}, "decide"),
    ({"message": "m", "example_arguments_patch": []}, "patch"), ({"message": "m"}, "text"),
])
def test_the_action_a_detail_offers_is_named(detail, action):
    assert refusal_action(detail) == action


@pytest.mark.parametrize("error_type", [ToolVisibleError, OperationValidationError])
def test_the_runtime_puts_the_action_beside_the_reason(error_type):
    def handler(arguments, context):
        raise refuse(error_type, "no such field", field="select.field", choices=["term", "label"])

    registry = ToolRegistry()
    registry.register(tool_definition("read_result", "none", {"type": "object"}, handler, description="Read."))
    result = call_tool(registry, "c", "read_result", {}, session_id="s")
    assert not result.ok
    [detail] = result.error_details
    assert detail["message"].startswith("no such field")
    assert (detail["field"], detail["choices"], refusal_action(detail)) == ("select.field", ["term", "label"], "choose")


@pytest.mark.parametrize("fix", [
    {"field": "artifact_id", "choices": ["run-a:ols_1", "run-a:checks_ols_1"]},
    {"next_call": {"tool_id": "read_reports", "arguments": {"run_id": "run-a"}}},
])
def test_the_next_action_reaches_the_provider_request(tmp_path, fix):
    """A field the model never receives offers nothing: check the outgoing request, not only the tool result."""
    import json

    from tests.test_egress import REMOTE
    from workbench.egress import egress_project
    from workbench.llm.client import _chat_request_payload

    payload = {"ok": False, "output": None, "error": "ToolVisibleError",
               "error_details": [{"message": "OPERATION_ARTIFACT_NOT_DECLARED: choose from choices.", **fix}]}
    messages = [{"role": "user", "content": "Read the fit."},
                {"role": "assistant", "tool_calls": [{"id": "a", "type": "function", "function": {
                    "name": "inspect_operation_artifact", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "a", "content": json.dumps(payload)}]
    with egress_project(tmp_path):
        sent = _chat_request_payload(messages, REMOTE, [{"type": "function", "function": {
            "name": "inspect_operation_artifact"}}])
    detail = json.loads(sent["messages"][-1]["content"])["error_details"][0]
    assert {key: detail[key] for key in fix} == fix
