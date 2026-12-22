"""Offline replay of misplaced operation-envelope fields, without provider calls."""

import asyncio
import copy
import json

import pytest
from jsonschema import Draft202012Validator

from tests.workflow_fixtures import dependent_step, workflow_step, model_branch
from tests.operation_request_fixtures import tool_request, node_conditions
from workbench.agent.operations import OperationRegistry
from workbench.agent.tools import (
    MAX_VALIDATION_DETAIL_CHARS, MAX_VALIDATION_MESSAGE_CHARS, ToolDefinition, ToolRegistry,
)
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.orchestration_proposals import OrchestrationProposals
from workbench.agent.workflow_contracts import validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError


def _request():
    return {
        "operation_id": "operation.multi_step", "operation_version": "v1",
        "target": {"run_id": "source-run", "node_ref": "stage:cleaned"},
        "preconditions": node_conditions(
            "node-operation-context/v1", "source-fingerprint", "source-run", "single_candidate",
        ),
        "changes": {"steps": [workflow_step("summary", "statistical.explore",
            {"operation": "describe", "selected_columns": ["x"]})]},
        "evidence_refs": ["source-run/stage:cleaned"],
        "expected_effect": ["Summarize the inspected source."], "risks": ["Descriptive only."],
    }


def _registry():
    schema = OperationRegistry().proposal_tool_schema()
    calls = []
    registry = ToolRegistry()
    registry.register(ToolDefinition(tool_id="run_operation", version="v1", input_schema=schema,
        side_effect="proposal", handler=lambda arguments, context: calls.append(arguments)))
    return registry, schema, calls


def _execute(registry, arguments):
    return asyncio.run(registry.execute(tool_request("replay", "run_operation", arguments), session_id="session"))


def _apply_example_patch(arguments, patch):
    corrected = copy.deepcopy(arguments)
    for edit in patch:
        path = edit["path"].removeprefix("/").split("/")
        parent = corrected
        for key in path[:-1]:
            parent = parent[key]
        if edit["op"] == "remove":
            del parent[path[-1]]
        else:
            assert edit["op"] == "move"
            origin = edit["from"].removeprefix("/").split("/")
            source = corrected
            for key in origin[:-1]:
                source = source[key]
            parent[path[-1]] = source.pop(origin[-1])
    return corrected


def _patch(result):
    return next(detail["example_arguments_patch"] for detail in result.error_details
        if "example_arguments_patch" in detail)


def test_duplicate_evidence_is_refused_with_a_patch_missing_evidence_is_optional_and_misplaced_evidence_moves_up():
    registry, schema, calls = _registry()
    valid = _request()
    duplicate = copy.deepcopy(valid)
    duplicate["changes"]["evidence_refs"] = valid["evidence_refs"][:]
    missing = copy.deepcopy(valid)
    del missing["evidence_refs"]
    misplaced = copy.deepcopy(duplicate)
    del misplaced["evidence_refs"]

    for arguments, expected_patch in (
        (duplicate, [{"op": "remove", "path": "/changes/evidence_refs"}]),
    ):
        original = copy.deepcopy(arguments)
        refused = _execute(registry, arguments)
        assert not refused.ok and refused.error == "invalid_tool_arguments" and not calls
        assert _patch(refused) == expected_patch
        corrected = _apply_example_patch(arguments, _patch(refused))
        assert corrected == valid and Draft202012Validator(schema).is_valid(corrected)
        assert arguments == original
        assert "not executed" in refused.error_details[0]["example_scope"]
        assert "resubmit" in refused.error_details[0]["example_scope"]

    optional = _execute(registry, copy.deepcopy(missing))
    assert optional.ok and calls == [missing]
    calls.clear()

    moved = _execute(registry, copy.deepcopy(misplaced))
    assert moved.ok and calls == [valid]
    calls.clear()

    accepted = _execute(registry, valid)
    assert accepted.ok and calls == [valid]


def test_large_envelope_gets_a_bounded_patch_that_preserves_all_source_and_intent_fields():
    registry, schema, calls = _registry()
    arguments = _request()
    arguments["expected_effect"] = ["The declared descriptive summary. " * 70]
    arguments["changes"]["evidence_refs"] = arguments["evidence_refs"][:]
    original = copy.deepcopy(arguments)
    assert len(json.dumps(arguments)) > MAX_VALIDATION_DETAIL_CHARS
    refused = _execute(registry, arguments)
    corrected = _apply_example_patch(arguments, _patch(refused))
    expected = copy.deepcopy(original)
    del expected["changes"]["evidence_refs"]
    assert corrected == expected and Draft202012Validator(schema).is_valid(corrected)
    assert len(json.dumps(refused.error_details[0])) < MAX_VALIDATION_DETAIL_CHARS
    assert arguments == original and not calls


@pytest.mark.parametrize("fault", ["conflicting_refs", "unknown_intent", "missing_steps", "empty_misplaced_refs"])
def test_ambiguous_or_incomplete_requests_never_get_an_envelope_correction(fault):
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"]["evidence_refs"] = arguments["evidence_refs"][:]
    if fault == "conflicting_refs":
        arguments["changes"]["evidence_refs"] = ["another-source/stage:cleaned"]
    elif fault == "unknown_intent":
        arguments["changes"]["extra_model"] = {"predictors": ["unrequested_control"]}
    elif fault == "missing_steps":
        del arguments["changes"]["steps"]
    else:
        del arguments["evidence_refs"]
        arguments["changes"]["evidence_refs"] = []
    original = copy.deepcopy(arguments)
    refused = _execute(registry, arguments)
    assert not refused.ok and refused.error == "invalid_tool_arguments" and not calls
    assert not any("example_arguments_patch" in d or "example_arguments" in d for d in refused.error_details)
    assert arguments == original



_STEP = '{"steps": [{"step_id": "fit", "operation_id": "model.genesis", "spec": {}, "depends_on": ["prep"]'


@pytest.mark.parametrize("closers", ["]}}", "]}]", "] } ]"])
def test_final_closers_in_the_wrong_order_are_refused_with_the_order_the_open_brackets_fix(closers):
    """QRData 352 (08cfac50 round) wrote `["x"]]}}` and live binary_logit on 27b6209a9 wrote `["x"]]}]` for
    `["x"]}]}`. Reordering is never executed (2026-12-15 decision): the refusal names the break and offers the
    object whose final closers follow the open brackets, when that object parses and is accepted."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _STEP + closers

    result = _execute(registry, arguments)

    assert not result.ok and calls == []
    breaks = {(d["text_breaks_at"], d["text_expected_close"], d["text_found"])
              for d in result.error_details if "text_breaks_at" in d}
    assert breaks == {(97, "}", "]")}
    offered = [d for d in result.error_details if "corrected_changes" in d or "closed_changes_refused" in d]
    assert offered
    if "corrected_changes" in offered[0]:
        assert offered[0]["closers"] == "}]}" and offered[0]["replace_closers_from_char"] == 97
        assert offered[0]["corrected_changes"]["steps"][0]["depends_on"] == ["prep"]
        assert "Nothing ran" in offered[0]["retry_hint"]


def test_an_extra_closer_before_more_fields_offers_no_guessed_object():
    """Live cs_hetero on 27b6209a9: an extra `]` before `, "step_id"` has more than one repair; none is offered."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = ('{"steps": [{"operation_id": "model.genesis", "spec": {"sections": [{"text": "a"}]}], '
                            '"step_id": "fit", "depends_on": []}]}')

    result = _execute(registry, arguments)

    assert not result.ok and calls == []
    assert not [d for d in result.error_details if "corrected_changes" in d]


def test_a_step_closed_with_the_wrong_bracket_is_named_with_the_bracket_to_write():
    """QRData 352 (08cfac50 round): a wrong closer that no swap makes parse stays refused, naming the closer."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = '{"steps": [{"step_id": "fit", "operation_id": "model.genesis", "spec": {}, "depends_on": ["prep"]]]}'

    refused = _execute(registry, arguments)

    assert not refused.ok and not calls
    detail = next(d for d in refused.error_details if d["path"] == "changes")
    assert "']' comes before the object opened last is closed; write '}' first" in detail["message"]
    assert len(detail["message"]) <= MAX_VALIDATION_MESSAGE_CHARS
    assert "operation was not executed" in detail["message"]

def test_run_operation_description_names_the_outer_evidence_position():
    registry = build_chain_tool_registry(context_tools=(),
        proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda arguments, context: None, run_operation=lambda arguments, context: None,
        plan_analysis=lambda arguments, context: None, inspect_analysis_completion=lambda arguments, context: None)
    description = next(d["description"] for d in registry.descriptors() if d["tool_id"] == "run_operation")
    assert all(field in description for field in ("evidence_refs", "expected_effect", "risks", "changes"))
    assert "top-level" in description and "inspected" in description
    assert "changes must be a JSON object" in description
    assert "expected_artifacts) go on that step in changes.steps, never on changes itself" in description
    assert "never a JSON-encoded string" in description


@pytest.mark.parametrize("text", ["{\"steps\": [", "{\"steps\": [" + " " * 5000],
    ids=["malformed", "oversized-malformed"])
def test_malformed_changes_string_names_the_callers_type_error_without_a_repaired_proposal(text):
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = text
    original = copy.deepcopy(arguments)

    refused = _execute(registry, arguments)

    assert not refused.ok and refused.error == "invalid_tool_arguments" and not calls
    detail = next(d for d in refused.error_details if d["path"] == "changes")
    assert detail["constraint"] == "type"
    assert detail["expected_type"] == "object" and detail["actual_type"] == "string"
    assert "caller supplied the string" in detail["message"]
    assert "operation was not executed" in detail["message"]
    assert "server did not convert an object to string" in detail["message"]
    assert "arguments.changes" in detail["message"]
    assert "inspect_operation_contract" in detail["message"]
    assert len(detail["message"]) <= MAX_VALIDATION_MESSAGE_CHARS
    assert len(json.dumps(detail)) < MAX_VALIDATION_DETAIL_CHARS
    assert not any("example_arguments" in d or "example_arguments_patch" in d
        for d in refused.error_details)
    assert arguments == original


@pytest.mark.parametrize("tool_id,changes,normalize", [
    ("inspect_x", "{\"steps\": [", None),
    ("run_operation", [], None),
    ("run_operation", {}, lambda arguments: {**arguments, "changes": "{\"steps\": ["}),
], ids=["other-tool", "other-type", "not-supplied-as-string"])
def test_changes_string_attribution_requires_the_callers_string_and_matching_contract(tool_id, changes, normalize):
    registry = ToolRegistry()
    calls = []
    registry.register(ToolDefinition(tool_id=tool_id, version="v1", side_effect="none",
        input_schema={"type": "object", "properties": {"changes": {"type": "object"}}},
        handler=lambda arguments, context: calls.append(arguments), normalize=normalize))
    refused = asyncio.run(registry.execute(tool_request(
        "replay", tool_id, {"changes": changes},
    ), session_id="session"))
    assert not refused.ok and refused.error == "invalid_tool_arguments" and not calls
    assert not any("caller supplied the string" in d["message"] for d in refused.error_details)


def test_boolean_changes_schema_keeps_ordinary_required_field_feedback():
    registry = ToolRegistry()
    registry.register(ToolDefinition(tool_id="inspect_x", version="v1", side_effect="none",
        input_schema={"type": "object", "required": ["question"],
            "properties": {"question": {"type": "string"}, "changes": True}},
        handler=lambda arguments, context: pytest.fail("invalid arguments executed")))
    refused = asyncio.run(registry.execute(tool_request("replay", "inspect_x", {"changes": {}}), session_id="session"))
    assert not refused.ok and refused.error == "invalid_tool_arguments"
    assert refused.error_details[0]["required_paths"] == ["arguments.question"]
    assert not any("example_arguments_patch" in d for d in refused.error_details)


def test_a_plan_that_claims_an_exclusion_no_step_applies_is_refused(tmp_path):
    """QRData 397: 'excluding Palm Beach county' with no filter fitted all 67 counties."""
    import pandas as pd
    import pytest
    data = tmp_path / "florida.parquet"
    pd.DataFrame({"county": ["Alachua", "PalmBeach", "Lee"], "buchanan00": [1, 2, 3], "perot96": [4, 5, 6]}).to_parquet(data)
    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    proposals.context_provider = type("Provider", (), {"project_root": tmp_path})()
    proposals.repository = type("Repository", (), {"root": tmp_path / "workbench"})()
    import workbench.data_operations as operations
    original = operations.resolve_data_column_cast_source
    operations.resolve_data_column_cast_source = lambda *a, **k: ({"source_artifact_id": "fixture"}, pd.read_parquet(tmp_path / "florida.parquet"))
    (tmp_path / "runs" / "run").mkdir(parents=True)
    fit = [workflow_step("fit", "model.genesis",
        {"branches": [model_branch("b", "buchanan00", ["perot96"])]})]
    target = {"run_id": "run", "node_ref": "stage:cleaned"}
    try:
        with pytest.raises(OperationValidationError, match="excludes 'PalmBeach' \\(column county\\), but the source still has 1 of 3 rows"):
            proposals._preflight_claimed_exclusions({"changes": {"steps": fit}, "target": target,
                                                     "expected_effect": ["Fit OLS excluding Palm Beach county"]})
        # 3724e8b2 round: the plan no longer said it, but the request did.
        request = "As the Palm Beach county is an outlier, we fit the model without Palm Beach county."
        with pytest.raises(OperationValidationError, match="the request asks to exclude 'PalmBeach' \\(column county\\), but the source still has 1 of 3 rows"):
            proposals._preflight_claimed_exclusions({"changes": {"steps": fit}, "target": target,
                                                     "expected_effect": ["Fit OLS of Buchanan00 on Perot96"]}, request)
        proposals._preflight_claimed_exclusions({"changes": {"steps": [workflow_step("s", "data.subset", {}), *fit]},
                                                 "target": target, "expected_effect": ["Fit OLS"]}, request)
        proposals._preflight_claimed_exclusions({"changes": {"steps": fit}, "target": target,
                                                 "expected_effect": ["Fit OLS"]}, "Fit the model on all counties.")
        for effect, steps in ((["Fit OLS excluding Palm Beach county"], [workflow_step("s", "data.subset", {}), *fit]),
                              (["Fit OLS without the leverage points"], fit),
                              (["Fit OLS on all counties"], fit)):
            proposals._preflight_claimed_exclusions({"changes": {"steps": steps}, "target": target, "expected_effect": effect})
    finally:
        operations.resolve_data_column_cast_source = original


def test_pack_step_frame_checks_run_before_the_person_is_asked(tmp_path):
    """QRData 374 (55ce11c1 round): periods written as ranges became a pending proposal."""
    import pandas as pd
    import pytest
    panel = pd.DataFrame([{"state": state, "year": year, "sales": float(state * 10 + year - 2000)}
                          for state in (1, 2, 3, 4) for year in range(2000, 2008)])
    panel.to_parquet(tmp_path / "panel.parquet")
    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    proposals.context_provider = type("Provider", (), {"project_root": tmp_path})()
    proposals.repository = type("Repository", (), {"root": tmp_path / "workbench"})()
    import workbench.data_operations as operations
    original = operations.resolve_data_column_cast_source
    operations.resolve_data_column_cast_source = lambda *a, **k: ({"source_artifact_id": "fixture"}, pd.read_parquet(tmp_path / "panel.parquet"))
    (tmp_path / "runs" / "run").mkdir(parents=True)
    target = {"run_id": "run", "node_ref": "stage:cleaned"}
    options = {"unit_column": "state", "time_column": "year", "treated_unit": "1"}

    def plan(pre, post, **spec):
        return {"target": target, "changes": {"steps": [workflow_step("fit", "synthetic_control.fit", {
            "input_mode": "typed", "column_bindings": {"outcomes": ["sales"]},
            "options": {**options, "pre_periods": pre, "post_periods": post}, **spec})]}}
    try:
        with pytest.raises(OperationValidationError, match="workflow step fit: SYNTHETIC_CONTROL_PERIOD_GAPS.*2001, 2002, 2003, 2006"):
            proposals._preflight_pack_steps(plan([2000, 2004], [2005, 2007]))
        proposals._preflight_pack_steps(plan(list(range(2000, 2005)), [2005, 2006, 2007]))
        # A step that reads another step's output is checked at execution, where that frame exists.
        proposals._preflight_pack_steps(plan([2000, 2004], [2005, 2007], source={"from_step": "prep", "output": "produced_dataset"}))
    finally:
        operations.resolve_data_column_cast_source = original



def test_a_test_familys_own_data_checks_run_before_the_person_is_asked(tmp_path):
    """QRData 070 (08cfac50 round): group_order ["1", "2"] for two counted rows was approved, then refused."""
    import pandas as pd
    import pytest
    pd.DataFrame({"events": [139, 154], "trials": [12933, 12938], "arm": ["fish oil", "placebo"]}).to_parquet(tmp_path / "trial.parquet")
    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    proposals.context_provider = type("Provider", (), {"project_root": tmp_path})()
    proposals.repository = type("Repository", (), {"root": tmp_path / "workbench"})()
    import workbench.data_operations as operations
    original = operations.resolve_data_column_cast_source
    operations.resolve_data_column_cast_source = lambda *a, **k: ({"source_artifact_id": "fixture"}, pd.read_parquet(tmp_path / "trial.parquet"))
    (tmp_path / "runs" / "run").mkdir(parents=True)
    target = {"run_id": "run", "node_ref": "stage:cleaned"}

    def plan(**options):
        return {"target": target, "changes": {"steps": [workflow_step("prop_test", "test.proportions", {
            "input_mode": "frame", "column_bindings": {"columns": ["events", "trials"]},
            "options": {"events_column": "events", "trials_column": "trials", **options}})]}}
    try:
        with pytest.raises(OperationValidationError, match=r"workflow step prop_test: test.proportions: proportions group_order "
                                                           r"must list the two groups \['row 1', 'row 2'\] \(without group_column"):
            proposals._preflight_pack_steps(plan(group_order=["1", "2"]))
        with pytest.raises(OperationValidationError, match=r"group_order must list the two groups \['fish oil', 'placebo'\]"):
            proposals._preflight_pack_steps(plan(group_column="arm", group_order=["fish", "placebo"]))
        proposals._preflight_pack_steps(plan(group_order=["row 2", "row 1"]))
        # QRData 079 (08cfac50 replay): input_mode omitted is filled as compilation fills it, not refused.
        omitted = plan(group_order=["row 2", "row 1"])
        del omitted["changes"]["steps"][0]["spec"]["input_mode"]
        proposals._preflight_pack_steps(omitted)
        proposals._preflight_pack_steps(plan(group_column="arm", group_order=["placebo", "fish oil"]))
        proposals._preflight_pack_steps(plan())
        # A family with no preflight, and a step reading another step's output, are checked when they run.
        proposals._preflight_pack_steps({"target": target, "changes": {"steps": [workflow_step(
            "t", "test.chi_square", {"input_mode": "frame", "column_bindings": {"columns": ["events", "arm"]}, "options": {}})]}})
        stepped = plan(group_order=["1", "2"])
        stepped["changes"]["steps"][0]["spec"]["source"] = {"from_step": "prep", "output": "produced_dataset"}
        proposals._preflight_pack_steps(stepped)
    finally:
        operations.resolve_data_column_cast_source = original

def test_period_lists_the_engine_would_refuse_are_refused_before_approval():
    """QRData 374 (6af0a0da round): range objects and a one-period pre list were approved, then failed in the engine."""
    import pytest
    def fit(pre, post):
        return [workflow_step("fit", "synthetic_control.fit", {
            "input_mode": "typed", "column_bindings": {"outcomes": ["sales"]},
            "options": {"unit_column": "state", "time_column": "year", "treated_unit": "1",
                        "pre_periods": pre, "post_periods": post}})]

    with pytest.raises(OperationValidationError, match="pre_periods lists each period, not a range object"):
        validate_workflow_steps(fit([{"low": 2000, "high": 2004}], [2005, 2006]))
    with pytest.raises(OperationValidationError, match="SYNTHETIC_CONTROL_INSUFFICIENT_PRE_PERIODS"):
        validate_workflow_steps(fit([2004], [2005, 2006]))
    with pytest.raises(OperationValidationError, match="must be disjoint"):
        validate_workflow_steps(fit([2003, 2004], [2004, 2005]))
    # What the engine accepts stays accepted: unsorted lists and string labels.
    validate_workflow_steps(fit([2004, 2003], [2005]))
    validate_workflow_steps(fit(["2003Q1", "2003Q2"], ["2003Q3"]))


def test_closed_fields_remain_available_from_the_authoritative_contract_tool():
    """The fields whose absence caused refusals ride in the index and match the contract tool."""
    from workbench.agent.context_tools_support.node_tools import _step_vocabulary_view
    from workbench.agent.protocol import step_vocabulary_lines
    from workbench.agent.workflow_contracts import workflow_step_vocabulary
    from workbench.agent.workflow_contract_parts.signature import published_step_signature

    index = step_vocabulary_lines()
    operations = ("test.t_tests", "treatment_effects.estimate", "statistical.derive_numeric", "time_series.granger")
    vocabulary = workflow_step_vocabulary()
    contracts = _step_vocabulary_view(vocabulary, operations)["step_operations"]
    for operation_id in operations:
        line = next(item for item in index.splitlines() if item.startswith(f"  - {operation_id} -> "))
        assert line.endswith(f" Fields: {published_step_signature(operation_id)}.")
        assert contracts[operation_id]["required"] == vocabulary["step_operations"][operation_id]["required"]
        assert contracts[operation_id]["fields"] and published_step_signature(operation_id)
    assert '"ATE"|"ATT"|"ATC"' in published_step_signature("treatment_effects.estimate")
    assert 'operator: "natural_log"|"multiply"' in published_step_signature("statistical.derive_numeric")
    assert "  - model.genesis -> " in index and "Fields:" not in next(
        item for item in index.splitlines() if item.startswith("  - model.genesis -> "))


def test_a_step_field_refusal_carries_the_steps_fields_and_a_semantic_one_does_not():
    import pytest
    with pytest.raises(OperationValidationError) as shape:
        validate_workflow_steps([workflow_step("t", "test.chi_square", {
            "input_mode": "frame", "column_bindings": {"row": "a", "column": "b"}, "options": {}})])
    assert "column_bindings.row is not a field here" in str(shape.value)
    assert 'Fields of test.chi_square: input_mode: "frame"; column_bindings: {columns: [string] (2+)}' in str(shape.value)
    with pytest.raises(OperationValidationError) as semantic:
        validate_workflow_steps([workflow_step("d", "statistical.derive_numeric", {
            "recipes": [{"operator": "multiply", "input_columns": ["a"], "output_name": "b"}]})])
    assert "requires 2 distinct input column(s)" in str(semantic.value) and "Fields of" not in str(semantic.value)


def test_the_mode_notice_matches_the_review_policy():
    from workbench.http.agent_turn_routes import _execution_mode_notice

    assert "read-only analysis included" in _execution_mode_notice("ask", "proposal_only")
    assert "read-only analysis runs at once" in _execution_mode_notice("ask", "auto_read_only")
    assert "Auto within plan" in _execution_mode_notice("auto", "auto_read_only")


def test_a_read_tool_takes_owner_run_id_as_its_missing_run_id_and_says_so():
    """172d65cd round: 6 show_dataset_rows calls sent owner_run_id (the other read tools' name) and no run_id."""
    import asyncio
    from workbench.agent.tools import ToolDefinition, ToolRegistry

    seen = []
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        tool_id="show_rows", version="v1", side_effect="none",
        input_schema={"type": "object", "required": ["run_id", "node_id"], "additionalProperties": False,
                      "properties": {"run_id": {"type": "string"}, "node_id": {"type": "string"}}},
        handler=lambda arguments, context: seen.append(arguments) or {"shown": True}))
    result = asyncio.run(registry.execute(tool_request(
        "c1", "show_rows", {"owner_run_id": "run_a", "active_head_run_id": "run_b", "node_id": "stage:cleaned"},
    ), session_id="s"))
    assert result.ok and seen == [{"run_id": "run_a", "node_id": "stage:cleaned"}]
    assert any("used owner_run_id as run_id" in note for note in result.output["workbench_notes"])
    only_head = asyncio.run(registry.execute(tool_request(
        "c2", "show_rows", {"active_head_run_id": "run_b", "node_id": "stage:cleaned"},
    ), session_id="s"))
    assert not only_head.ok and only_head.error == "invalid_tool_arguments"


def test_an_undeclared_source_refusal_names_the_source_to_write_or_how_to_chain():
    import pytest
    subset = workflow_step("subset_data", "data.subset",
        {"columns": ["y", "x"], "filters": [{"column": "x", "op": "gt", "value": 0}]})
    fit = dependent_step("fit", "model.genesis", ["subset_data"],
        {"model_family": "ols", "branches": [model_branch("b", "y", ["x"])]})
    look = dependent_step("look", "statistical.explore", ["subset_data"],
        {"operation": "summarize", "selected_columns": ["x"]})
    for path in ([subset, fit], [subset, look, {**fit, "depends_on": ["look"]}]):
        bound = validate_workflow_steps(path)[-1]
        assert bound["spec"]["source"] == {"from_step": "subset_data", "output": "produced_dataset"}
        assert "subset_data" in bound["depends_on"] and "source" not in fit["spec"]
    with pytest.raises(OperationValidationError) as two:
        validate_workflow_steps([subset, {**subset, "step_id": "other"}, {**fit, "depends_on": ["subset_data", "other"]}])
    assert all(term in str(two.value) for term in ("independent", "subset_data", "other", "Chain the transformations"))
    fit["spec"]["source"] = {"from_step": "subset_data", "output": "produced_dataset"}
    validate_workflow_steps([subset, fit])


def test_a_required_field_with_one_allowed_value_is_filled_when_omitted_and_checked_when_given():
    """input_mode was omitted 8 times in the 172d65cd and 3724e8b2 rounds; "frame" is its only value."""
    import pytest
    spec = {"column_bindings": {"time": "t", "cause": "x", "effect": "y"}, "options": {"time_order": "sort_by_time", "max_lag": 2}}
    [step] = validate_workflow_steps([workflow_step("g", "time_series.granger", spec)])
    assert step["spec"]["input_mode"] == "frame"
    with pytest.raises(OperationValidationError, match="input_mode must be one of: frame"):
        validate_workflow_steps([workflow_step("g", "time_series.granger", {**spec, "input_mode": "summary"})])


def test_a_proposal_nested_in_changes_moves_beside_it_and_a_source_on_changes_says_where_it_belongs():
    """3f281a47 round: QRData 033 wrote the proposal inside changes, which now moves beside changes; 368 and 381 put
    source on changes."""
    registry, _, calls = _registry()
    nested = {"changes": {key: value for key, value in _request().items() if key != "changes"}}
    nested["changes"]["steps"] = _request()["changes"]["steps"]
    moved = _execute(registry, nested)
    assert moved.ok and calls == [_request()]
    calls.clear()
    sourced = _request()
    sourced["changes"]["source"] = {"from_step": "summary", "output": "produced_dataset"}
    refused = _execute(registry, sourced)
    assert not refused.ok and not calls
    assert any("changes.steps[i].spec.source" in detail.get("hint", "") for detail in refused.error_details)


def test_a_step_field_or_an_earlier_proposal_on_changes_says_where_it_belongs():
    """6af0a0da round: QRData 349/352/397 put expected_artifacts on changes; 381 wrote steps_existing."""
    registry, _, calls = _registry()
    request = _request()
    request["changes"]["expected_artifacts"] = ["model"]
    refused = _execute(registry, request)
    assert not refused.ok and not calls
    [hint] = [detail["hint"] for detail in refused.error_details if detail.get("hint")]
    assert hint == "expected_artifacts belongs to one step: set changes.steps[i].expected_artifacts on each step that needs it."
    request = _request()
    request["changes"]["steps_existing"] = list(request["changes"]["steps"])
    refused = _execute(registry, request)
    assert not refused.ok and not calls
    [hint] = [detail["hint"] for detail in refused.error_details if detail.get("hint")]
    assert hint.startswith("changes holds only steps; steps of an earlier operation are not listed again.")
    assert hint.endswith("set target.node_ref to that node.")


def test_recipe_and_range_refusals_say_what_to_write():
    """3f281a47 round: QRData 106/380 named derived_variable operands; 380 wrote an expression; 355 an open range."""
    def recipe(recipe_operation, parameters, inputs=("a", "b")):
        return [workflow_step("make", "data.feature_recipe", {
            "recipe_id": "r", "recipe_operation_id": recipe_operation, "inputs": list(inputs), "output": "c",
            "parameters": parameters})]

    with pytest.raises(OperationValidationError, match=r"inputs\[0\] <operator> inputs\[1\]"):
        validate_workflow_steps(recipe("derived_variable", {"left": "a", "right": "b"}))
    with pytest.raises(OperationValidationError, match=r"denominator is 'a \+ b'; it must be one of inputs \['a', 'b'\]"):
        validate_workflow_steps(recipe("ratio", {"numerator": "a", "denominator": "a + b", "zero_policy": "fail_closed"}))
    recode = [workflow_step("code", "data.recode", {
        "column": "educ", "output": "hs", "rules": [{"from": {"low": 0, "high": 11}, "to": 0}, {"from": {"low": 12}, "to": 1}]})]
    with pytest.raises(OperationValidationError, match=r"rules\[1\]\.from\.high is required"):
        validate_workflow_steps(recode)


def test_broken_json_text_names_where_it_breaks_for_any_object_field():
    """cs_hetero.open.1 (2026-12-07) spent ten of its sixty requests resending the same broken `completion`
    string: the refusal said only "expected an object, got string", so nothing told it where the text broke."""

    schema = {"type": "object", "required": ["completion"], "properties": {"completion": {"type": "object"}}}
    calls = []
    registry = ToolRegistry()
    registry.register(ToolDefinition(tool_id="plan_tool", version="v1", input_schema=schema,
                                     side_effect="proposal", handler=lambda arguments, context: calls.append(arguments)))
    broken = '{"playbooks": ["ols"], "source": {"id": "x"]'
    refused = asyncio.run(registry.execute(tool_request(
        "replay", "plan_tool", {"completion": broken},
    ), session_id="session"))

    detail = next(item for item in refused.error_details if item["path"] == "completion")
    assert "completion: broken JSON at char" in detail["message"]
    assert "send completion as a JSON object" in detail["message"]
    assert not calls


_OPEN_STEP = ('{"steps": [{"step_id": "a", "operation_id": "statistical.explore", '
              '"spec": {"operation": "describe", "selected_columns": ["x"]}, '
              '{"step_id": "b", "operation_id": "statistical.explore", '
              '"spec": {"operation": "describe", "selected_columns": ["x"]}, "depends_on": ["a"]}]}')


def test_a_step_left_open_before_the_next_step_is_closed_at_the_comma():
    """Live qrdata.380 on 07d2913fa left a step open before `, {"step_id"`: an object member starts with a key,
    so the step closed before that comma. The refusal names that place and offers the closed object; nothing runs."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _OPEN_STEP

    result = _execute(registry, arguments)

    assert not result.ok and calls == []
    detail = next(d for d in result.error_details if d["path"] == "changes")
    comma = _OPEN_STEP.index(', {"step_id": "b"')
    assert detail["insert_before_char_in_order"] == [{"char": comma, "insert": "}"}]
    assert detail["text_breaks_at"] == comma and "text_found" not in detail
    assert f"char {comma}: an object is still open" in detail["message"]
    assert len(detail["message"]) <= MAX_VALIDATION_MESSAGE_CHARS
    assert [step["step_id"] for step in detail["corrected_changes"]["steps"]] == ["a", "b"]
    assert "Nothing ran" in detail["retry_hint"]


def test_a_closed_step_that_is_still_invalid_names_the_place_and_the_field():
    """The same open step without its step_id: the closing place is still offered, with what the closed object
    still lacks and where, and no corrected object."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _OPEN_STEP.replace('{"step_id": "a", ', '{', 1)

    detail = next(d for d in _execute(registry, arguments).error_details if d["path"] == "changes")

    assert calls == [] and "corrected_changes" not in detail
    assert detail["insert_before_char_in_order"][0]["insert"] == "}"
    assert "steps[0]" in detail["closed_changes_refused"] and "'step_id' is a required property" in detail[
        "closed_changes_refused"]


def test_a_closed_object_too_long_for_the_refusal_still_names_where_to_close():
    """Live qrdata.116 and qrdata.364 on 07d2913fa: the closed object was valid but longer than a refusal detail
    holds, and the refusal named no place to close. The edits are kept without the object."""
    registry, _, calls = _registry()
    arguments = _request()
    columns = json.dumps([f"column_{index}" for index in range(12)])
    steps = ", ".join(f'{{"step_id": "s{index}", "operation_id": "statistical.explore", "spec": '
                      f'{{"operation": "describe", "selected_columns": {columns}}}}}' for index in range(6))
    text = '{"steps": [' + steps + ']'
    arguments["changes"] = text

    detail = next(d for d in _execute(registry, arguments).error_details if d["path"] == "changes")

    assert calls == [] and "corrected_changes" not in detail
    assert detail["insert_before_char_in_order"] == [{"char": len(text), "insert": "}"}]
    assert "Apply these edits" in detail["retry_hint"]
    assert len(json.dumps(detail)) < MAX_VALIDATION_DETAIL_CHARS


_COMPLETE_STEPS = ('{"steps": [{"step_id": "summary", "operation_id": "statistical.explore", '
                   '"spec": {"operation": "describe", "selected_columns": ["x"]}}]}')


@pytest.mark.parametrize("surplus", ["}", "}}", "]}", "}\n"])
def test_surplus_closers_after_a_complete_object_are_named_for_deletion(surplus):
    """Seventeen recorded changes texts finished their object and then wrote one or two more closers; the refusal
    named only the break. The text before the surplus is the whole object, so the refusal says to delete the
    surplus and offers the object; nothing runs."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _COMPLETE_STEPS + surplus

    result = _execute(registry, arguments)

    assert not result.ok and calls == []
    detail = next(d for d in result.error_details if d["path"] == "changes")
    end = len(_COMPLETE_STEPS)
    assert detail["delete_from_char"] == end and detail["text_breaks_at"] == end
    assert detail["corrected_changes"] == json.loads(_COMPLETE_STEPS)
    assert f"complete before char {end}" in detail["message"] and "delete" in detail["message"]
    assert len(detail["message"]) <= MAX_VALIDATION_MESSAGE_CHARS
    assert "Nothing ran" in detail["retry_hint"]


def test_surplus_closer_followed_by_more_members_is_not_cut():
    """A closer followed by more members could belong to any earlier level; deleting from it would drop content,
    so no deletion is offered."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _COMPLETE_STEPS + '}, "risks": []}'

    detail = next(d for d in _execute(registry, arguments).error_details if d["path"] == "changes")

    assert calls == [] and "delete_from_char" not in detail and "corrected_changes" not in detail


def test_surplus_closer_after_broken_text_is_not_called_complete():
    """A closer left over after text that is itself broken does not mark a complete object; no deletion is
    offered and the message does not call the text complete."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _COMPLETE_STEPS.replace('"steps": [', '"steps" [') + "}"

    detail = next(d for d in _execute(registry, arguments).error_details if d["path"] == "changes")

    assert calls == [] and "delete_from_char" not in detail and "complete before" not in detail["message"]


def test_surplus_closers_after_an_object_that_is_still_invalid_name_the_field():
    """Deleting the surplus leaves a step without its operation: the deletion is still named, with what the object
    still lacks and where, and no corrected object."""
    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = _COMPLETE_STEPS.replace('"operation_id": "statistical.explore", ', "") + "}"

    detail = next(d for d in _execute(registry, arguments).error_details if d["path"] == "changes")

    assert calls == [] and "corrected_changes" not in detail
    assert detail["delete_from_char"] == len(_COMPLETE_STEPS.replace('"operation_id": "statistical.explore", ', ""))
    assert "steps[0]" in detail["closed_changes_refused"]


def test_request_projection_keeps_failed_call_identity_but_does_not_teach_broken_objects():
    from workbench.agent.model import _to_openai_wire_messages

    registry, _, calls = _registry()
    arguments = _request()
    arguments["changes"] = json.dumps(arguments["changes"])[:-1]
    refused = _execute(registry, arguments)
    assert not refused.ok and not calls
    call = {"tool_call_id": "replay", "tool_id": "run_operation", "arguments": arguments}
    batch = [{"role": "assistant", "tool_calls": [call]},
             {"role": "tool", "name": "run_operation", "tool_call_id": "replay",
              "content": json.dumps(refused.to_payload())}]
    original = copy.deepcopy(batch)
    assistant, tool = _to_openai_wire_messages(batch)
    offered = assistant["tool_calls"][0]
    assert offered["id"] == tool["tool_call_id"] == "replay"
    assert json.loads(offered["function"]["arguments"]) == {k: v for k, v in arguments.items() if k != "changes"}
    detail = json.loads(tool["content"])["error_details"][0]
    assert detail["corrected_changes"] == _request()["changes"]
    assert batch == original and not calls
    reused = _to_openai_wire_messages([*batch, batch[0], dict(batch[1], content='{"ok":true}')])
    assert json.loads(reused[2]["tool_calls"][0]["function"]["arguments"]) == arguments
    for patch in ({"tool_call_id": "other"}, {"name": "other"}, {"content": '{"ok":true}'}):
        wire = _to_openai_wire_messages([batch[0], dict(batch[1], **patch)])
        assert json.loads(wire[0]["tool_calls"][0]["function"]["arguments"]) == arguments


def test_inspection_builds_one_native_workflow_shape_without_picking_methods_or_values():
    from workbench.agent.request_projection import _workflow_builder

    vocabulary = {"step_operations": {"projection.read": {
        "required": ["inputs", "policy"], "field_types": {"inputs": "list", "policy": "object"},
        "fields": {"optional": "omit"}}}}
    fields = {"operation_id": "operation.multi_step", "required": ["operation_id", "changes"]}
    output = {"contract": {"step_vocabulary": vocabulary}}
    template = _workflow_builder(fields, output)
    assert template["operation_id"] == fields["operation_id"]
    step, = template["changes"]["steps"]
    assert step["operation_id"] == "projection.read" and step["spec"] == {"inputs": "array", "policy": "object"}
    assert _workflow_builder(dict(fields, operation_id="other"), output) is None
    assert _workflow_builder(fields, dict(output, truncated_sections=["contract"])) is None
    vocabulary["step_operations"]["another"] = {}
    assert _workflow_builder(fields, output) is None
