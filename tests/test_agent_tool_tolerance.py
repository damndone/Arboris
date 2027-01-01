"""The harness absorbs harmless argument variations and says what it did (free-route round, 2026-10-22).

35 tool calls were refused in 8 tasks; most were node identity the backend binds
anyway, or identity a read tool does not take. Each correction is reported back
to the model as ``workbench_notes``; anything ambiguous is still refused.
"""

import pytest

from tests.workflow_fixtures import model_branch, workflow_step
from tests.operation_request_fixtures import node_target, call_tool, tool_definition
from workbench.agent.operations import OperationRegistry, normalize_operation_target
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.tools import ToolDefinition, ToolRegistry, ToolVisibleError, tool_note, validation_details
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.contract_help import help_for
from workbench.agent.workflow_contract_parts import validation
from workbench.agent.workflow_contract_parts.validation import _validate_step_spec


def _target_schema(operation_id):
    schema = OperationRegistry().proposal_tool_schema()
    return next(s for s in schema["oneOf"] if s["properties"]["operation_id"]["const"] == operation_id)["properties"]["target"]


def test_backend_bound_identity_is_optional_for_every_node_operation():
    for operation_id in ("operation.multi_step", "model.rerun", "metadata.edit", "graph.fork"):
        target = _target_schema(operation_id)
        assert not {"node_hash", "forest_node_key"} & set(target["required"]), operation_id
        assert {"node_hash", "forest_node_key"} <= set(target["properties"]), operation_id
    assert "artifact_id" not in _target_schema("operation.multi_step")["required"]
    # A data step outside a workflow is not bound by the backend: it still names its artifact.
    assert "artifact_id" in _target_schema("data.subset")["required"]


def _normalize(arguments):
    notes = []
    from workbench.agent import tools
    token = tools._TOOL_NOTES.set(notes)
    try:
        return normalize_operation_target(OperationRegistry(), arguments), notes
    finally:
        tools._TOOL_NOTES.reset(token)


def test_identity_an_operation_does_not_use_is_dropped_with_a_note():
    arguments = {"operation_id": "model.rerun", "target": {"run_id": "r", "node_ref": "model:ols_1", "artifact_id": "ols_1"}}
    normalized, notes = _normalize(arguments)
    assert normalized["target"] == {"run_id": "r", "node_ref": "model:ols_1"}
    assert any("artifact_id" in note for note in notes)
    workflow = {"operation_id": "operation.multi_step",
                "target": node_target("r", "stage:cleaned", "h", "k")}
    normalized, notes = _normalize(workflow)
    assert normalized["target"] == {"run_id": "r", "node_ref": "stage:cleaned"}


def test_node_id_means_node_ref_but_a_contradiction_is_left_for_validation():
    normalized, notes = _normalize({"operation_id": "operation.multi_step", "target": {"run_id": "r", "node_id": "stage:cleaned"}})
    assert normalized["target"] == {"run_id": "r", "node_ref": "stage:cleaned"} and notes
    contradictory, _ = _normalize({"operation_id": "operation.multi_step",
                                   "target": {"run_id": "r", "node_ref": "stage:cleaned", "node_id": "stage:raw"}})
    assert contradictory["target"]["node_id"] == "stage:raw"


def _registry(definition):
    registry = ToolRegistry()
    registry.register(definition)
    return registry


def test_a_read_tool_ignores_identity_it_does_not_take_and_says_so():
    seen = {}
    definition = tool_definition("inspect_analysis_completion", "none",
        {"type": "object", "properties": {"source": {"type": "object"}}, "additionalProperties": False},
        lambda arguments, context: seen.setdefault("arguments", arguments) and {"status": "partial"})
    result = call_tool(_registry(definition), "c", "inspect_analysis_completion",
        {"owner_run_id": "r", "op_node_id": "model:ols_1", "active_head_run_id": "r"}, session_id="s")
    assert result.ok and seen["arguments"] == {}
    assert "ignored" in result.output["workbench_notes"][0]


def test_a_tool_that_changes_state_still_refuses_unknown_fields():
    definition = tool_definition("write_thing", "artifact",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda arguments, context: {"done": True})
    result = call_tool(_registry(definition), "c", "write_thing", {"owner_run_id": "r"}, session_id="s")
    assert not result.ok and result.error == "invalid_tool_arguments"


def test_notes_from_a_handler_reach_the_model():
    def handler(arguments, context):
        tool_note("read run r2 under head r1")
        return {"value": 1}
    definition = tool_definition("inspect_x", "none",
        {"type": "object", "properties": {}, "additionalProperties": False}, handler)
    result = call_tool(_registry(definition), "c", "inspect_x", {}, session_id="s")
    assert result.output == {"value": 1, "workbench_notes": ["read run r2 under head r1"]}


def test_a_refused_analysis_loop_intent_shows_its_reason():
    from workbench.analysis_loop.plan import PlanValidationError
    from workbench.agent.tools import _is_agent_input_fault

    assert _is_agent_input_fault(PlanValidationError("COMPARISON_TARGET_REQUIRED: pass target.result_id", code="x"))
    assert not _is_agent_input_fault(RuntimeError("internal"))
    assert issubclass(ToolVisibleError, Exception)


def test_a_read_naming_a_branch_of_the_head_as_the_head_reads_it_under_the_head(tmp_path):
    import json
    from workbench.agent import tools

    root = tmp_path / "project"
    for run, source in (("run-b", None), ("run-c", "run-b"), ("run-x", None)):
        (root / "runs" / run).mkdir(parents=True)
        manifest = {"run_id": run, **({"dataset_source": {"source_run_id": source}} if source else {})}
        (root / "runs" / run / "run_manifest.json").write_text(json.dumps(manifest))
    ChainStore(root / "workbench").create_root(chain_id="chain-a", run_family_id="legacy-family:run-b",
                                               active_head_run_id="run-b", agent_session_id="s")
    provider = NodeOperationContextProvider(root)
    notes = []
    token = tools._TOOL_NOTES.set(notes)
    try:
        assert provider._tool_active_head("chain-a", "run-c", "run-c") == "run-b"
        assert notes and "run-c" in notes[0]
        assert provider._tool_active_head("chain-a", "run-c", "run-b") == "run-b"
        # Not of this conversation's lineage: still refused.
        for requested, owner in (("run-x", "run-x"), ("run-c", "run-x")):
            try:
                provider._tool_active_head("chain-a", requested, owner)
            except ToolVisibleError as exc:
                assert str(exc).startswith("ACTIVE_HEAD_MISMATCH")
            else:
                raise AssertionError(f"{requested} was accepted")
    finally:
        tools._TOOL_NOTES.reset(token)


def test_a_single_string_for_a_list_of_strings_is_a_one_item_list():
    seen = {}
    definition = tool_definition("plan_x", "proposal",
        {"type": "object", "properties": {"completion": {"type": "object", "properties": {
            "playbooks": {"type": "array", "items": {"type": "string"}}}}, "count": {"type": "integer"}},
            "additionalProperties": False},
        lambda arguments, context: seen.setdefault("arguments", arguments) and {"saved": True})
    result = call_tool(_registry(definition), "c", "plan_x", {"completion": {"playbooks": "iv"}}, session_id="s")
    assert result.ok and seen["arguments"] == {"completion": {"playbooks": ["iv"]}}
    assert "one-item list" in result.output["workbench_notes"][0]
    for text in ('["broken"', " " * 4000 + '["iv"]'):
        refused = call_tool(_registry(definition), "c", "plan_x", {"completion": {"playbooks": text}}, session_id="s")
        assert not refused.ok, "Never wrap an undecoded container as a single string"
    # Other type errors are not guessed at.
    refused = call_tool(_registry(definition), "c", "plan_x", {"count": "three"}, session_id="s")
    assert not refused.ok


def _genesis_spec(**overrides):
    spec = {"model_family": "panel_ols", "entity_col": "firm", "time_col": "year",
            "branches": [model_branch("firm_fe", "y", ["x"])]}
    return {**spec, **overrides}


def test_a_branch_cannot_switch_family_or_panel_effects():
    import pytest
    validate = validation.validate_model_genesis_spec
    spec = _genesis_spec(branches=[{"branch_id": "re", "outcome": "y", "predictors": ["x"], "model_family": "random_effects"}])
    with pytest.raises(OperationValidationError, match="own model.genesis step"):
        validate(spec)


def test_identical_branches_are_refused_as_one_fit():
    import pytest
    validate = validation.validate_model_genesis_spec
    spec = _genesis_spec(branches=[model_branch("pooled_ols", "y", ["x"]),
                                   model_branch("firm_fe", "y", ["x"])])
    with pytest.raises(OperationValidationError, match="same specification"):
        validate(spec)
    validate(_genesis_spec(branches=[model_branch("a", "y", ["x"]),
                                     model_branch("b", "y", ["x", "z"])]))


def test_an_ols_cluster_refusal_names_the_rerun_route():
    assert "model.rerun" in help_for("model.genesis ols does not accept panel entity_col or time_col")
    text = help_for("model.genesis ols model_options does not accept field(s): cluster")
    assert "model.rerun" in text and "accepts" in text
    assert "model.rerun" not in help_for("model.genesis survival_cox model_options does not accept field(s): event_col")


# Hy3 / Step-5 free-route rounds (2026-10-23): variants that mean one thing are corrected with a note.

def _genesis_step(spec):
    return {"operation_id": "operation.multi_step", "operation_version": "v1",
            "target": {"run_id": "r", "node_ref": "stage:cleaned"},
            "changes": {"steps": [workflow_step("fit", "model.genesis", spec)]}}


def test_a_step_field_written_in_every_branch_is_moved_to_the_step():
    spec = {"model_family": "iv_2sls", "covariance": "robust", "branches": [
        {"branch_id": "a", "outcome": "y", "predictors": ["x"], "iv_endog": ["edu"], "iv_instruments": ["z"]},
        {"branch_id": "b", "outcome": "y", "predictors": [], "iv_endog": ["edu"], "iv_instruments": ["z"]}]}
    normalized, notes = _normalize(_genesis_step(spec))
    step = normalized["changes"]["steps"][0]["spec"]
    assert step["iv_endog"] == ["edu"] and step["iv_instruments"] == ["z"]
    assert all("iv_endog" not in branch and "iv_instruments" not in branch for branch in step["branches"])
    assert any("iv_endog" in note for note in notes)
    # Branches that disagree are not merged: validation refuses them.
    spec["branches"][1]["iv_endog"] = ["other"]
    kept, _ = _normalize(_genesis_step(spec))
    assert kept["changes"]["steps"][0]["spec"]["branches"][1]["iv_endog"] == ["other"]


def test_explore_columns_mean_selected_columns_but_a_filter_op_is_refused_naming_operator():
    arguments = {"operation_id": "operation.multi_step", "operation_version": "v1", "target": {"run_id": "r", "node_ref": "n"},
                 "changes": {"steps": [workflow_step("e", "statistical.explore", {
                     "operation": "summarize_detail", "columns": ["months"],
                     "filters": [{"column": "drug", "op": "eq", "value": 0}]})]}}
    normalized, notes = _normalize(arguments)
    spec = normalized["changes"]["steps"][0]["spec"]
    assert spec["selected_columns"] == ["months"] and "columns" not in spec
    assert spec["filters"] == [{"column": "drug", "op": "eq", "value": 0}]
    assert len(notes) == 1
    with pytest.raises(OperationValidationError, match=r"filters\[0\] takes column, operator and value; it has column, op, value"):
        _validate_step_spec("statistical.explore", spec)
    _validate_step_spec("statistical.explore", {**spec, "filters": [{"column": "drug", "operator": "eq", "value": 0}]})


def test_an_omitted_version_is_the_operations_only_one():
    normalized, notes = _normalize({"operation_id": "operation.multi_step", "target": {"run_id": "r", "node_ref": "n"},
                                    "changes": {"steps": []}})
    assert normalized["operation_version"] == "v1" and notes


def test_the_completion_check_accepts_the_sha256_it_was_given():
    from workbench.agent.completion import INSPECT_SCHEMA
    assert validation_details(INSPECT_SCHEMA, {"source": {"run_id": "r", "artifact_id": "a", "sha256": "f" * 64}}) == []


def test_a_rerun_contract_read_on_a_data_node_names_the_model_nodes(tmp_path):
    import pytest
    from workbench.agent.context_tools_support.requests import InspectOperationContractRequest
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    project = create_project(tmp_path, "rerun-contract")
    source = tmp_path / "data.csv"
    from tests.test_agent_completion_sensitivity import _leverage_frame
    _leverage_frame().to_csv(source, index=False)
    run_id = run_workflow(project.root, [source], mode="auto", model_type="ols", y="rent", x=["density"])["run_id"]
    ChainStore(project.root / "workbench").create_root(chain_id="chain-a", run_family_id="f", active_head_run_id=run_id,
                                                       agent_session_id="s")
    provider = NodeOperationContextProvider(project.root)
    with pytest.raises(Exception, match=r"no contract for model\.rerun@v1 on stage:cleaned .*pass node_id model:"):
        provider.inspect_operation_contract(InspectOperationContractRequest(
            request_id="r", owner_run_id=run_id, op_node_id="stage:cleaned", active_head_run_id=run_id,
            operation_id="model.rerun"), operation_registry=OperationRegistry())


def test_a_model_option_near_an_accepted_name_is_refused_naming_the_accepted_options():
    """2026-12-15 decision: a near spelling is never guessed; the refusal lists what the family accepts."""
    spec = {"model_family": "survival_cox", "branches": [model_branch("a", "months", ["drug"])],
            "model_options": {"event_col": "event", "tie_method": "efron"}}
    normalized, notes = _normalize(_genesis_step(spec))
    assert normalized["changes"]["steps"][0]["spec"]["model_options"] == spec["model_options"] and not notes
    with pytest.raises(OperationValidationError) as refused:
        _validate_step_spec("model.genesis", normalized["changes"]["steps"][0]["spec"])
    assert "event_col" in str(refused.value) and "accepts: event_column" in help_for(str(refused.value))


def _plan_tool(seen):
    return ToolDefinition(tool_id="plan_y", version="v1", side_effect="proposal",
        input_schema={"type": "object", "properties": {"question": {"type": "string"}, "completion": {"type": "object"},
                                                       "completion_evidence": {"type": "object"}},
                      "additionalProperties": False},
        handler=lambda arguments, context: seen.setdefault("arguments", arguments) and {"saved": True})


def test_arguments_written_in_the_models_own_markup_are_split_back_into_fields():
    # Hy3, free-route Auto iv_weak (2026-10-23): two update_plan fields fused into one key.
    seen = {}
    key = ('completion<tool_sep:6124c78e>\n<arg_value:6124c78e>{"playbooks": ["ols"]}</arg_value:6124c78e>\n'
           '<arg_key:6124c78e>completion_evidence')
    result = call_tool(_registry(_plan_tool(seen)), "c", "plan_y",
        {key: '{"models": [{"run_id": "r", "artifact_id": "ols_1"}]}', "question": "q"}, session_id="s")
    assert result.ok, result
    assert seen["arguments"] == {"question": "q", "completion": {"playbooks": ["ols"]},
                                 "completion_evidence": {"models": [{"run_id": "r", "artifact_id": "ols_1"}]}}
    assert "tool-call markup" in result.output["workbench_notes"][0]


def test_markup_that_does_not_parse_into_names_and_values_is_left_for_validation():
    seen = {}
    for key in ('completion<tool_sep:1><arg_value:1>{}</arg_value:1>',  # a value without its name
                'question<tool_sep:1><arg_value:1>x</arg_value:1><arg_key:1>completion'):  # a name already given
        result = call_tool(_registry(_plan_tool(seen)), "c", "plan_y", {key: "{}", "question": "q"},
            session_id="s")
        assert not result.ok and result.error == "invalid_tool_arguments", key


def test_another_librarys_covariance_name_is_refused_naming_the_workbenchs():
    arguments = _genesis_step({"model_family": "ols", "covariance": "nonrobust",
                               "branches": [model_branch("b", "y", ["x"])]})
    normalized, notes = _normalize(arguments)
    spec = normalized["changes"]["steps"][0]["spec"]
    assert spec["covariance"] == "nonrobust" and not notes
    with pytest.raises(OperationValidationError, match="covariance must be one of: robust, hc3, clustered, unadjusted, hac"):
        _validate_step_spec("model.genesis", spec)


def _object_tool(seen):
    return ToolDefinition(tool_id="plan_z", version="v1", side_effect="proposal",
        input_schema={"type": "object", "properties": {"note": {"type": "string"}, "changes": {"type": "object"}},
                      "additionalProperties": False},
        handler=lambda arguments, context: seen.setdefault("arguments", arguments) and {"saved": True})


def test_an_object_sent_as_complete_json_text_is_that_object_and_a_string_field_stays_a_string():
    seen = {}
    result = call_tool(_registry(_object_tool(seen)), "c", "plan_z",
        {"changes": '{"steps": []}', "note": '{"steps": []}'}, session_id="s")
    assert result.ok and seen["arguments"] == {"changes": {"steps": []}, "note": '{"steps": []}'}
    assert "JSON text" in result.output["workbench_notes"][0]
    cut = call_tool(_registry(_object_tool({})), "c", "plan_z", {"changes": '{"steps": ['}, session_id="s")
    assert not cut.ok and cut.error == "invalid_tool_arguments"


def test_an_endogenous_predictor_is_corrected_but_a_stray_contract_argument_is_left_to_refuse():
    arguments = _genesis_step({"model_family": "iv_2sls", "iv_endog": ["education"], "iv_instruments": ["z"],
                               "branches": [model_branch("a", "y", ["education", "age"])]})
    arguments["changes"]["step_operation_ids"] = ["model.genesis"]
    normalized, notes = _normalize(arguments)
    assert normalized["changes"]["step_operation_ids"] == ["model.genesis"]
    assert normalized["changes"]["steps"][0]["spec"]["branches"][0]["predictors"] == ["age"]
    assert len(notes) == 1


def test_a_workflow_step_named_as_the_operation_reads_that_step():
    from workbench.agent.context_tools_support.registration import _workflow_step_contract_request
    from workbench.agent.operations import OperationRegistry

    registry = OperationRegistry()

    def redirect(arguments):
        return _workflow_step_contract_request(arguments, registry)

    assert redirect({"operation_id": "report.compose"})["step_operation_ids"] == ["report.compose"]
    assert redirect({"operation_id": "model.did"}) == {"operation_id": "operation.multi_step",
                                                       "step_operation_ids": ["model.did"]}
    assert redirect({"operation_id": "report.compose"})["operation_id"] == "operation.multi_step"
    assert redirect({"operation_id": "model.rerun"}) == {"operation_id": "model.rerun"}
    assert redirect({"operation_id": "no.such"}) == {"operation_id": "no.such"}


def test_the_protocol_names_required_model_options_by_family():
    from workbench.agent.protocol import chain_agent_protocol

    assert "survival_cox: " in chain_agent_protocol(OperationRegistry())
    assert "(required: event_column)" in chain_agent_protocol(OperationRegistry())


def test_a_flat_model_genesis_step_is_refused_with_the_family_step_it_can_be_resent_as():
    arguments = _genesis_step({"model_family": "ols", "outcome": "score", "predictors": ["tutoring"],
                               "model_options": {"cluster": "classroom"}})
    with pytest.raises(ToolVisibleError) as refused:
        _normalize(arguments)
    text = str(refused.value)
    assert "model.genesis takes branches" in text and "nothing ran" in text
    assert '"operation_id": "model.ols"' in text and '"model_family"' not in text
    assert "still refused" not in text


def test_a_flat_model_genesis_step_of_an_unknown_family_is_left_for_validation():
    arguments = _genesis_step({"model_family": "no_such_family", "outcome": "y", "predictors": ["x"]})
    normalized, _ = _normalize(arguments)
    assert normalized["changes"]["steps"][0]["operation_id"] == "model.genesis"


def test_a_null_optional_field_of_a_family_step_is_read_as_not_given():
    arguments = _genesis_step({})
    arguments["changes"]["steps"][0] = workflow_step(
        "did_model", "model.did", {"by_group": None, "did_mode": "two_by_two", "did_post_col": "post", "did_treat_col": "treated",
                 "entity_col": "store", "outcome": "employment", "predictors": [], "time_col": "period"})
    normalized, notes = _normalize(arguments)
    step = normalized["changes"]["steps"][0]
    assert step["operation_id"] == "model.genesis" and "by_group" not in step["spec"]
    assert any("by_group was null" in note for note in notes)


@pytest.mark.parametrize("polynomials, shown", [
    ({"experience": 2}, '[{"column": "experience", "degree": 2}]'),
    ("experience", None),
])
def test_polynomials_sent_as_a_mapping_are_refused_with_one_object_per_column(polynomials, shown):
    from workbench.model_terms import ModelTermError, validate_branch_terms

    with pytest.raises(ModelTermError) as refused:
        validate_branch_terms({"outcome": "y", "predictors": ["experience"], "polynomials": polynomials})
    assert str(refused.value).startswith("polynomials must be a list")
    assert (shown in str(refused.value)) if shown else str(refused.value) == "polynomials must be a list"


@pytest.mark.parametrize("text", [r'{"id":1,"\u0069d":2}', '{"rows":[{"n":1,"n":2}]}', '{"n":NaN}', '{"n":1e400}', ' ' * 3999 + '{}'])
@pytest.mark.parametrize("location", ["key", "value", "encoded"])
def test_every_encoded_tool_form_refuses_ambiguous_arguments_before_the_handler(text, location):
    seen = {}
    initial, last = (text, "{}") if location == "key" else ("{}", text)
    key = f"completion<tool_sep:1><arg_value:1>{initial}</arg_value:1><arg_key:1>completion_evidence"
    arguments = {key: last} if location != "encoded" else {"completion": text}
    result = call_tool(_registry(_plan_tool(seen)), "c", "plan_y", arguments, session_id="s")
    assert not seen and not result.ok and result.error == "invalid_tool_arguments"


@pytest.mark.parametrize("schema", [
    {"type": ["object", "null"]},
    {"anyOf": [{"type": "object"}, {"type": "null"}]},
])
def test_encoded_fields_consult_the_entire_declaration_and_preserve_strings(schema):
    seen = {}
    tool = _object_tool(seen)
    tool.input_schema["properties"].update(changes=schema, note={"type": ["object", "string"]})
    key = 'changes<tool_sep:1><arg_value:1> {"steps": []} </arg_value:1><arg_key:1>note'
    result = call_tool(_registry(tool), "c", "plan_z", {key: '{"x":1,"x":2}'}, session_id="s")
    assert result.ok and seen["arguments"] == {"changes": {"steps": []}, "note": '{"x":1,"x":2}'}


def test_decode_only_unambiguous_structured_values_across_nested_forms():
    seen = {}
    tool = _object_tool(seen)
    shape = tool.input_schema.copy()
    tool.input_schema.clear()
    tool.input_schema["allOf"] = [{"anyOf": [shape]}]
    result = call_tool(_registry(tool), "c", "plan_z", {"changes": ' \t {"steps": []}\r\n'}, session_id="s")
    assert result.ok and seen["arguments"]["changes"] == {"steps": []}
    seen.clear()
    shape["properties"]["changes"] = {"anyOf": [{"type": "object"}, {"type": "string"}]}
    result = call_tool(_registry(tool), "c", "plan_z", {"changes": ' {"steps": []}'}, session_id="s")
    assert result.ok and seen["arguments"]["changes"] == ' {"steps": []}'


def test_contract_advice_needs_one_matching_form_with_json_typed_constants():
    from workbench.agent.tool_arguments import _discriminated_branch

    branches = [{"properties": {"op": {"const": "measure"}, "scale": {"const": value}}}
                for value in (True, 1, None)]
    for forms in (branches, branches[::-1]):
        schema = {"oneOf": forms}
        assert _discriminated_branch(schema, {"op": "measure"}) is None
        assert _discriminated_branch(schema, {"op": "measure", "scale": 1}) is branches[1]
        assert _discriminated_branch(schema, {"op": "measure", "scale": None}) is branches[2]
        assert _discriminated_branch({"oneOf": forms * 2}, {"op": "measure", "scale": 1}) is None
