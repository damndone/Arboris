"""A cut in Agent-visible output says how much it left out (lint agent-cuts-state-omissions)."""
from __future__ import annotations

from workbench.agent.bounds import (
    Cut,
    _bounded_anova_rows,
    _bounded_honest_did,
    _bounded_labels,
    _bounded_numeric_fields,
    _bounded_ordinal_probabilities,
    _bounded_probability_map,
    _bounded_quantile_fits,
)
from workbench.agent.context_tools_support.identification import _omitted_terms
from workbench.agent.context_tools_support.summaries_facts import _bounded_persisted_model_facts, persisted_model_window
from workbench.agent.delivery import delivery_digest, delivery_lines
from workbench.agent.delivery_gap import with_delivery_gap
from workbench.agent.numeric_grounding import Finding
from workbench.agent.recall import conversation_index, index_text
from workbench.agent.session import JsonlSessionRepository


def test_bounded_projections_do_not_materialize_the_tail_to_count_it():
    from workbench.services.family_evidence import head

    class SizedItems:
        def __len__(self):
            return 10_000_000

        def __iter__(self):
            yield from range(3)
            raise AssertionError("Use the collection size without traversing data outside the declared bound")

    assert head(SizedItems(), 3) == ([0, 1, 2], 9_999_997)
    assert head((i for i in range(5)), 3) == ([0, 1, 2], 2)
    assert head(SizedItems(), 0) == ([], 10_000_000)


def test_rows_left_out_are_counted_and_short_inputs_are_unchanged():
    rows = [{"term": f"t{index}", "p_value": 0.5} for index in range(30)]
    cut = _bounded_anova_rows(rows, limit=24)
    assert len(cut.value) == 24 and cut.omitted == 6
    assert _bounded_anova_rows(rows[:3]) == Cut([{"term": "t0", "p_value": 0.5}, {"term": "t1", "p_value": 0.5},
                                                  {"term": "t2", "p_value": 0.5}], 0)


def test_a_nested_cut_is_named_inside_the_row_it_shortened():
    row = {"row": 1, "probabilities": {f"c{index}": 0.01 for index in range(20)}}
    projected, = _bounded_ordinal_probabilities([row]).value
    assert len(projected["probabilities"]) == 16 and projected["probabilities_omitted"] == 4
    fits = _bounded_quantile_fits({"0.5": {"quantile": 0.5, "coefficients": {
        f"x{index}": {"estimate": 1.0} for index in range(40)}}})
    assert fits.value["0.5"]["coefficients_omitted"] == 8


def test_cuts_below_keyed_entries_are_totalled():
    cut = _bounded_probability_map({f"k{index}": [0.1] * 10 for index in range(18)}, limit=8)
    assert cut.omitted == 2 and cut.nested_omitted == 16 * 2
    tree = _bounded_honest_did({"rm": {"rows": list(range(15))}})
    assert tree.value["rm"]["rows"] == list(range(12)) and tree.nested_omitted == 3


def test_label_lists_say_how_many_labels_were_left_out():
    labels = [f"level {index}" for index in range(20)]
    assert _bounded_labels(labels).omitted == 4
    fields = _bounded_numeric_fields({"levels": labels}, fields=(), list_fields=("levels",))
    assert len(fields["levels"]) == 16 and fields["levels_omitted"] == 4
    assert "levels_omitted" not in _bounded_numeric_fields({"levels": labels[:3]}, fields=(), list_fields=("levels",))


def test_persisted_models_and_their_coefficients_name_what_is_not_shown():
    models = [{"model_id": f"ols_{index}", "nobs": 10,
               "coefficients": {f"x{term}": {"estimate": 1.0} for term in range(10)}} for index in range(3)]
    assert persisted_model_window(models)[1] == 1
    first = _bounded_persisted_model_facts(models)[0]
    assert len(first["coefficients"]) == 8 and first["coefficients_omitted"] == 2
    assert first["coefficients_reader"] == "inspect_project_model_coefficients"


def test_omitted_terms_beyond_the_listed_ones_are_counted():
    result = {"omitted_terms": [{"variable": f"v{index}", "term": f"v{index}", "reason": "zero_variance"}
                                for index in range(40)]}
    fields = _omitted_terms(result)
    assert len(fields["omitted_terms"]) == 32 and fields["omitted_terms_not_listed"] == 8
    assert _omitted_terms({}) == {}


def test_delivery_text_ends_its_lists_with_how_many_more():
    check = {"status": "partial", "missing": [f"gap:{index}" for index in range(10)],
             "verified_artifacts": [{"run_id": "r", "artifact_id": f"a{index}"} for index in range(8)],
             "omitted_verified_artifacts": 5, "dropped_references_omitted": 0}
    digest = delivery_digest(check)
    assert digest["omitted_verified_artifacts"] == 5 and "dropped_references_omitted" not in digest
    text = "\n".join(delivery_lines(digest))
    assert "gap:7 and 2 more" in text and "and 5 more" in text
    message = with_delivery_gap({"role": "assistant", "content": "Done."},
                                {"content": "Done.", "completion_check": {**check, "missing": check["missing"] * 2}})
    assert "and 8 more" in message["content"]


def test_a_group_comparison_finding_counts_the_statistics_it_does_not_quote():
    assert Finding("a, b", ("1",), kind="group_comparison", closest_omitted=3).to_dict()["closest_omitted"] == 3
    assert "closest_omitted" not in Finding("1.5", ("1.4",)).to_dict()


def test_the_conversation_index_says_older_conversations_exist(tmp_path):
    repository = JsonlSessionRepository(tmp_path / "workbench")
    for index in range(3):
        repository.create_session(f"s{index}", chain_id="c", role="chain")
        repository.append(f"s{index}", "message", {"role": "user", "content": f"Question {index}"})
    items = conversation_index(repository, limit=2)
    assert len(items) == 2 and items[-1]["older_conversations_not_listed"] == 1
    assert "1 older conversations are not listed" in index_text(items)
    assert "older_conversations_not_listed" not in conversation_index(repository)[-1]


def test_unexpected_fields_past_the_shown_paths_are_counted():
    """R6: the paths of unexpected fields were cut to five without a count."""
    from types import SimpleNamespace

    from workbench.agent.tools import MAX_VALIDATION_ERRORS, _unexpected_field_help

    extra = {f"extra_{index}": 1 for index in range(MAX_VALIDATION_ERRORS + 2)}
    error = SimpleNamespace(schema={"properties": {"kept": {}}}, instance={"kept": 1, **extra}, absolute_path=[])
    help_ = _unexpected_field_help(error, ())
    assert len(help_["unexpected_paths"]) == MAX_VALIDATION_ERRORS and help_["unexpected_paths_omitted"] == 2
    few = SimpleNamespace(schema={"properties": {"kept": {}}}, instance={"kept": 1, "extra": 1}, absolute_path=[])
    assert "unexpected_paths_omitted" not in _unexpected_field_help(few, ())


def test_an_unknown_tool_names_how_many_registered_tools_it_did_not_list(tmp_path):
    import asyncio

    from tests.test_v192_agent_addressing_r1 import _setup

    _, registry = _setup(tmp_path)
    count = len(registry.descriptors())
    result = asyncio.run(registry.execute({"tool_call_id": "c", "tool_id": "no_such_tool", "arguments": {}},
                                          session_id="chain-session"))
    message = result.error_details[0]["message"]
    assert not result.ok and count > 24 and message.endswith(f"and {count - 24} more")


def test_design_findings_past_the_twelve_shown_are_counted(tmp_path):
    import json

    from tests.operation_request_fixtures import write_project_run as _write_project_run
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.context_tools_support.requests import InspectResultSummaryRequest

    _write_project_run(tmp_path)
    folder = tmp_path / "runs" / "run-a" / "measurement"
    folder.mkdir(parents=True, exist_ok=True)
    request = InspectResultSummaryRequest(request_id="r", owner_run_id="run-a", op_node_id="model:ols_1",
                                          active_head_run_id="run-a")
    provider = NodeOperationContextProvider(tmp_path)
    (folder / "design_precheck.json").write_text(json.dumps({"findings": [{"kind": "k", "index": i} for i in range(15)]}))
    payload = provider.inspect_design_advisories(request)
    assert len(payload["design_findings"]) == 12 and payload["design_findings_omitted"] == 3
    (folder / "design_precheck.json").write_text(json.dumps({"findings": [{"kind": "k"}]}))
    assert "design_findings_omitted" not in provider.inspect_design_advisories(request)
    from workbench.artifacts import register_artifact

    assert "cleaning" not in payload
    (folder.parent / "artifacts_index.json").write_text('{"artifacts":[]}')
    path = folder.parent / "cleaning_actions.json"
    path.write_text(json.dumps({"actions": [{"action": "duplicate_rows_found", "rows": 4,
                                            "kept": True, "message": "private"}]}))
    register_artifact(folder.parent, "cleaning_actions", path, "metadata", "cleaning", [])
    notice = provider.inspect_design_advisories(request)["cleaning"]
    assert notice["exact_repeats_kept"] == 4 and "private" not in str(notice)
    path.write_text(path.read_text().replace("4", "5"))
    assert "cleaning" not in provider.inspect_design_advisories(request), "Only cite verified cleaning decisions"


def test_an_executed_step_counts_model_branches_past_the_sixteen_it_names(tmp_path):
    from tests.test_agent_operation_artifact_bindings import _completed_branch
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.operations import OperationRecordStore

    root, record, artifact_id = _completed_branch(tmp_path)
    outputs = record.outputs
    outputs["workflow_state"]["steps"]["summary"]["model_branches"] = [
        {"branch_id": f"b{index}", "run_id": "run-child", "model_id": "ols_1"} for index in range(18)]
    record = OperationRecordStore(root / "workbench").append_status(record.record_id, "completed", outputs=outputs)
    entry = NodeOperationContextProvider(root).executed_workflow_results(record)[0]
    assert len(entry["model_branches"]) == 16 and entry["model_branches_omitted"] == 2


def test_item_fields_names_every_field_for_the_caller_to_cut():
    from workbench.agent.context_tools_support.result_selection import item_fields

    rows = [{f"f{index}": "x" for index in range(10)}] * 2
    assert item_fields({"rows": rows}) == [f"f{index}" for index in range(10)]
