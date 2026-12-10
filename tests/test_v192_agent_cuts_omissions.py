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
