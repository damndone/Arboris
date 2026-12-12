"""A causal choice answers with the most supported direct edge of the graph over the measured variables.

Panels qr55-ask-4684a355 and acdd6305: from identical test.causal_direction results, five choices of which
variable causes the other flipped run to run between the point estimate and "no causal relationship"; one
reply reasoned that a direction not determined at 95% means no causal relationship exists. User decision
2026-12-11: "x causes y" between measured variables is the direct edge x -> y, and no direct edge is no causal
relationship; the directed-path relation is reported beside it.
"""
import json

import numpy as np
import pandas as pd
import pytest

from workbench.agent import causal_choice_check, option_check
from workbench.statistical_test_causal_direction import causal_directions


def _uniform(rng, n):
    return rng.uniform(-1, 1, n)


def _chain(n=2000, seed=4):
    rng = np.random.default_rng(seed)
    x = _uniform(rng, n)
    m = 0.9 * x + _uniform(rng, n)
    return pd.DataFrame({"x_level": x, "m_level": m, "y_level": 0.9 * m + _uniform(rng, n)})


def _confounded(n=2000, seed=4):
    rng = np.random.default_rng(seed)
    c = _uniform(rng, n)
    return pd.DataFrame({"a_level": 0.9 * c + _uniform(rng, n), "b_level": 0.9 * c + _uniform(rng, n), "c_level": c})


def _question(first, second):
    return ("Which cause-and-effect relationship is more likely?\n"
            f"A. {first} causes {second}\nB. {second} causes {first}\n"
            f"C. The causal relation is double sided between {first} and {second}\n"
            "D. No causal relationship exists\nPlease answer with A, B, C, or D.")


def _tool(results):
    return {"role": "tool", "content": json.dumps({"family": "causal_direction", "results": results})}


NO_EDGE = "no direct edge"


def _direct(x, y, n=2000, seed=4, covariates=0):
    rng = np.random.default_rng(seed)
    first = _uniform(rng, n)
    frame = pd.DataFrame({x: first, y: 0.9 * first + _uniform(rng, n)})
    for index in range(covariates):
        frame[f"a_long_covariate_name_{index:02d}"] = rng.uniform(-1, 1, n) ** 3
    return frame


def _relation(most_supported, shares, determined=False, variables=("x_level", "y_level"), relation=None):
    return {"test_type": "causal_direction", "variables": list(variables), "effect": {
        "confidence_level": 0.95, "most_supported_edge": most_supported, "most_supported_edge_determined": determined,
        "bootstrap_share": shares, "causal_relation": relation}}


@pytest.mark.parametrize("option, claimed", [
    ("X_level causes Y_level", "x_level causes y_level"),
    ("Y level causes X level", "y_level causes x_level"),
    ("x_level is caused by y_level", "y_level causes x_level"),
    ("y_level -> x_level", "y_level causes x_level"),
    ("The causal relation is double sided between x_level and y_level", "both"),
    ("No causal relationship exists", causal_choice_check.NEITHER),
    ("x_level and y_level are correlated", None),
    ("No association detected", None),
    ("Statistically independent", None),
    ("Neither option has enough evidence", None),
])
def test_each_option_is_read_as_the_relation_it_claims(option, claimed):
    assert causal_choice_check.claim(option, ("x_level", "y_level")) == claimed


@pytest.mark.parametrize("option, claimed", [
    ("PKC causes p44/42", "pkc causes p44_42"),
    ("p44-42 causes PKC", "p44_42 causes pkc"),
    ("P44.42 is caused by pkc", "pkc causes p44_42"),
])
def test_a_name_written_with_other_punctuation_is_the_same_column(option, claimed):
    assert causal_choice_check.claim(option, ("pkc", "p44_42")) == claimed


def test_a_cause_through_another_variable_is_a_causal_relation_whatever_columns_are_in_the_graph():
    frame = _chain()
    for columns in (["x_level", "y_level"], ["x_level", "m_level", "y_level"]):
        effect = causal_directions(frame, columns, {"focus": ["x_level", "y_level"]})[0]["effect"]
        assert effect["causal_relation"] == "x_level causes y_level" and effect["causal_relation_determined"] is True
        assert sum(effect["causal_relation_share"].values()) == pytest.approx(1.0)


def test_the_total_effect_is_the_product_of_the_coefficients_along_the_path():
    effect = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {"focus": ["x_level", "y_level"]})
    row = effect[0]["effect"]
    mediated = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {})
    by_pair = {tuple(item["variables"]): item["effect"]["coefficient"] for item in mediated}
    direct = row["coefficient"] if row["direct_edge"] else 0.0
    path = by_pair[("x_level", "m_level")] * by_pair[("m_level", "y_level")]
    assert row["total_effect"] == pytest.approx(direct + path, rel=1e-9)
    assert "causal relation: x_level causes y_level (a directed path) in 100% of resamples, determined" in row["conclusion"]


def test_a_shared_cause_is_neither_causing_the_other():
    effect = causal_directions(_confounded(), ["a_level", "b_level", "c_level"],
                               {"focus": ["a_level", "b_level"]})[0]["effect"]
    assert effect["causal_relation_estimate"] == causal_choice_check.NEITHER
    assert effect["total_effect"] == 0.0
    assert "neither causes the other (a directed path)" not in effect["conclusion"]


@pytest.mark.parametrize("role,edge", [("user", NO_EDGE), ("tool", "no direct …"), ("tool", "unavailable")])
def test_only_complete_causal_evidence_can_correct_a_choice(role, edge):
    message = dict(_tool([_relation(edge, {})]), role=role)
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: A", [message]) is None


def test_the_conclusion_leads_with_the_most_supported_direct_edge():
    effect = causal_directions(_direct("x_level", "y_level"), ["x_level", "y_level"], {})[0]["effect"]
    assert effect["most_supported_edge"] == "x_level -> y_level" and effect["most_supported_edge_determined"] is True
    assert effect["conclusion"].startswith("most supported direct edge: x_level -> y_level in ")
    assert effect["bootstrap_share"][effect["most_supported_edge"]] == max(effect["bootstrap_share"].values())


def test_no_causal_relationship_chosen_over_a_supported_direction_is_withdrawn():
    shares = {"x_level -> y_level": 0.59, "y_level -> x_level": 0.36, NO_EDGE: 0.05}
    reply = ("The direction is not determined at the 95% level, so no causal relationship can be established.\n"
             "No causal relationship exists.\n\nFINAL ANSWER: D")
    found = causal_choice_check.finding(_question("x_level", "y_level"), reply,
                                        [_tool([_relation("x_level -> y_level", shares)])])
    assert found["claim"] == causal_choice_check.NEITHER and found["supported_options"] == ["A"]
    message = causal_choice_check.correction_message(found)
    assert "x_level -> y_level 59%" in message and "not determined at the 95% level" in message
    assert "not by itself no causal relationship" in message


def test_a_direction_chosen_where_no_direct_edge_is_most_supported_is_withdrawn():
    shares = {"x_level -> y_level": 0.30, "y_level -> x_level": 0.12, NO_EDGE: 0.58}
    found = causal_choice_check.finding(_question("x_level", "y_level"), "x_level causes y_level.\nFINAL ANSWER: A",
                                        [_tool([_relation(NO_EDGE, shares, relation="x_level causes y_level")])])
    assert found["most_supported"] == NO_EDGE and found["supported_options"] == ["D"]
    message = causal_choice_check.correction_message(found)
    assert "no direct edge is no causal relationship" in message
    assert "Through other variables, the most supported relation is x_level causes y_level" in message


def test_a_two_way_choice_is_told_the_acyclic_graph_cannot_show_one():
    shares = {"x_level -> y_level": 0.7, "y_level -> x_level": 0.3, NO_EDGE: 0.0}
    found = causal_choice_check.finding(_question("x_level", "y_level"), "Both ways.\nFINAL ANSWER: C",
                                        [_tool([_relation("x_level -> y_level", shares)])])
    assert "cannot show a two-way relation" in causal_choice_check.correction_message(found)


def test_the_supported_choice_and_unrelated_questions_pass():
    shares = {"x_level -> y_level": 0.59, "y_level -> x_level": 0.36, NO_EDGE: 0.05}
    evidence = [_tool([_relation("x_level -> y_level", shares)])]
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: A", evidence) is None
    assert causal_choice_check.finding(_question("p_level", "q_level"), "FINAL ANSWER: D", evidence) is None
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D", []) is None
    assert causal_choice_check.finding("What is the mean of x_level?", "FINAL ANSWER: 3", evidence) is None
    no_edge = [_tool([_relation(NO_EDGE, {NO_EDGE: 0.7, "x_level -> y_level": 0.3})])]
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D", no_edge) is None


def test_the_latest_result_for_the_pair_decides():
    earlier = _relation(NO_EDGE, {NO_EDGE: 0.6})
    later = _relation("y_level -> x_level", {"y_level -> x_level": 0.7, NO_EDGE: 0.3})
    found = causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D",
                                        [_tool([earlier]), _tool([later])])
    assert found["supported_options"] == ["B"]


def test_a_result_whose_names_were_cut_is_passed_over_for_the_earlier_full_one():
    shares = {"x_level -> y_level": 0.59, "y_level -> x_level": 0.36, NO_EDGE: 0.05}
    full = _relation("x_level -> y_level", shares)
    cut = _relation("x_level -> y_level", shares, variables=("[omitted: result string budget]", "y_le"))
    found = causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D",
                                        [_tool([full]), _tool([cut])])
    assert found["supported_options"] == ["A"]


def test_the_bounded_view_given_to_the_model_keeps_the_pair_and_the_edge():
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    frame = _direct("x_level", "y_level", covariates=17)
    columns = list(frame.columns)
    results = causal_directions(frame, columns, {"focus": ["x_level", "y_level"]})
    shown, _ = _public_operation_artifact_result("workflow_capability_result", {"result": {
        "operation_id": "test.causal_direction", "source_columns": columns,
        "result": {"family": "causal_direction", "results": results}}})
    row = shown["results"][0]
    assert row["variables"] == ["x_level", "y_level"]
    assert row["effect"]["most_supported_edge"] == "x_level -> y_level"
    assert isinstance(row["effect"]["bootstrap_share"], dict)
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D", [_tool(shown)])


def test_a_real_result_reaches_the_check_through_its_tool_message():
    results = causal_directions(_direct("x_level", "y_level"), ["x_level", "y_level"], {})
    found = causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D", [_tool(results)])
    assert found["most_supported"] == "x_level -> y_level" and found["determined"] is True


def test_the_final_letter_is_read_once_for_every_check():
    assert option_check.chosen_letter("I lean to A.\nFINAL ANSWER: **b**") == "B"
    assert option_check.chosen_letter("no letter here") is None


def test_every_answer_check_that_withdraws_a_draft_is_named_to_the_person():
    from typing import get_args, get_type_hints

    from workbench.agent.core_parts.finish import ANSWER_CHECKS
    from workbench.http.responses.agent import AgentMessage

    named = set(get_args(get_type_hints(AgentMessage, include_extras=True)["withdrawn_by"].__args__[0]))
    assert named == {*ANSWER_CHECKS, "number_check"}


def test_prose_sorted_before_a_name_cannot_spend_the_budget_the_name_needs():
    from workbench.agent.context_tools_support.summaries_public_values import (
        _bounded_public_result_value, _PublicResultBudget)

    row = {"conclusion": "a" * 300, "definition": "b" * 300, "variables": ["x_level", "y_level"], "estimate": 0.5}
    shown = _bounded_public_result_value(row, budget=_PublicResultBudget(remaining_string_characters=320))
    assert shown["variables"] == ["x_level", "y_level"] and shown["estimate"] == 0.5
    assert list(shown)[:4] == ["conclusion", "definition", "estimate", "variables"]
    assert shown["definition"] == "b" * 6 and shown["_omitted_item_count"] == 1


def _graph_frame(n=600):
    rng = np.random.default_rng(21)
    c = _uniform(rng, n)
    frame = pd.DataFrame({"a_level": 0.9 * c + _uniform(rng, n), "b_level": 0.9 * c + _uniform(rng, n), "c_level": c})
    return frame.assign(flag=[0, 1] * (n // 2), label=["u", "v", "w"] * (n // 3), on=[True, False] * (n // 2),
                        d_level=rng.uniform(-1, 1, n) ** 3)


def test_the_workflow_step_states_the_continuous_columns_its_graph_leaves_out():
    from workbench.agent.workflow_capability_adapters import get_workflow_capability_adapter

    adapter = get_workflow_capability_adapter("statistical_test")
    raw = {"operation_id": "test.causal_direction", "input_mode": "frame",
           "column_bindings": {"columns": ["a_level", "b_level"]}, "options": {"bootstrap_replications": 50}}
    payload = adapter.execute(_graph_frame(), adapter.validate_request("test.causal_direction", raw)).payload
    [row] = payload["result"]["results"]
    assert row["effect"]["left_out_columns"] == ["c_level", "d_level"]
    assert row["effect"]["left_out_count"] == 2 and row["effect"]["graph_room"] == 18
    full = {**raw, "column_bindings": {"columns": ["a_level", "b_level", "c_level", "d_level"]}}
    [row] = adapter.execute(_graph_frame(), adapter.validate_request("test.causal_direction", full)).payload[
        "result"]["results"][:1]
    assert row["effect"]["left_out_columns"] == [] and row["effect"]["left_out_count"] == 0


def test_a_named_run_on_the_whole_table_states_the_same():
    from workbench.statistical_tests import run_named_statistical_test

    payload = run_named_statistical_test(_graph_frame(), family="causal_direction",
                                         analysis_columns=["a_level", "b_level"], bootstrap_replications=50)
    assert payload["results"][0]["effect"]["left_out_columns"] == ["c_level", "d_level"]


def _graph_result(left_out, room=18, edge="x_level -> y_level"):
    row = _relation(edge, {edge: 0.9, NO_EDGE: 0.1})
    row["effect"].update({"left_out_columns": left_out, "left_out_count": len(left_out), "graph_room": room})
    return row


def test_a_choice_from_a_graph_that_leaves_out_columns_is_asked_to_graph_them_first():
    found = causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: A",
                                        [_tool([_graph_result(["c_level", "d_level"])])])
    assert found["kind"] == "incomplete_graph" and found["left_out_columns"] == ["c_level", "d_level"]
    message = causal_choice_check.correction_message(found)
    assert "leaves out 2 continuous column(s) of the data: c_level, d_level" in message
    assert "say for each one left out why it cannot be a common cause" in message


def test_the_graph_question_is_asked_once_and_not_when_the_graph_is_full_or_has_no_room():
    asked = {"role": "user", "name": causal_choice_check.MESSAGE_NAME,
             "content": "... leaves out 2 continuous column(s) of the data: c_level, d_level ..."}
    question = _question("x_level", "y_level")
    assert causal_choice_check.finding(question, "FINAL ANSWER: A", [_tool([_graph_result(["c_level"])]), asked]) is None
    assert causal_choice_check.finding(question, "FINAL ANSWER: A", [_tool([_graph_result([])])]) is None
    assert causal_choice_check.finding(question, "FINAL ANSWER: A", [_tool([_graph_result(["c_level"], room=0)])]) is None
    found = causal_choice_check.finding(question, "FINAL ANSWER: D", [_tool([_graph_result(["c_level"])]), asked])
    assert found["most_supported"] == "x_level -> y_level"
