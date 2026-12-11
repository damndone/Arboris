"""A causal choice answers with the most supported causal relation, not with the direct edge or "undetermined".

Panels qr55-ask-4684a355 and acdd6305: from identical test.causal_direction results, five choices of which
variable causes the other flipped run to run between the point estimate and "no causal relationship"; one
reply reasoned that a direction not determined at 95% means no causal relationship exists.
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


def _relation(most_supported, shares, determined=False, variables=("x_level", "y_level")):
    return {"test_type": "causal_direction", "variables": list(variables), "effect": {
        "confidence_level": 0.95, "causal_relation": {
            "most_supported": most_supported, "determined": determined, "estimate": most_supported,
            "bootstrap_share": shares}}}


@pytest.mark.parametrize("option, claimed", [
    ("X_level causes Y_level", "x_level causes y_level"),
    ("Y level causes X level", "y_level causes x_level"),
    ("x_level is caused by y_level", "y_level causes x_level"),
    ("y_level -> x_level", "y_level causes x_level"),
    ("The causal relation is double sided between x_level and y_level", "both"),
    ("No causal relationship exists", causal_choice_check.NEITHER),
    ("x_level and y_level are correlated", None),
])
def test_each_option_is_read_as_the_relation_it_claims(option, claimed):
    assert causal_choice_check.claim(option, ("x_level", "y_level")) == claimed


def test_a_cause_through_another_variable_is_a_causal_relation_whatever_columns_are_in_the_graph():
    frame = _chain()
    for columns in (["x_level", "y_level"], ["x_level", "m_level", "y_level"]):
        relation = causal_directions(frame, columns, {"focus": ["x_level", "y_level"]})[0]["effect"]["causal_relation"]
        assert relation["most_supported"] == "x_level causes y_level" and relation["determined"] is True
        assert sum(relation["bootstrap_share"].values()) == pytest.approx(1.0)


def test_the_total_effect_is_the_product_of_the_coefficients_along_the_path():
    effect = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {"focus": ["x_level", "y_level"]})
    row = effect[0]["effect"]
    mediated = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {})
    by_pair = {tuple(item["variables"]): item["effect"]["coefficient"] for item in mediated}
    direct = row["coefficient"] if row["direct_edge"] else 0.0
    path = by_pair[("x_level", "m_level")] * by_pair[("m_level", "y_level")]
    assert row["causal_relation"]["total_effect"] == pytest.approx(direct + path, rel=1e-9)
    assert row["conclusion"].startswith("causal relation in the graph with m_level: x_level causes y_level")


def test_a_shared_cause_is_neither_causing_the_other():
    effect = causal_directions(_confounded(), ["a_level", "b_level", "c_level"],
                               {"focus": ["a_level", "b_level"]})[0]["effect"]
    assert effect["causal_relation"]["estimate"] == causal_choice_check.NEITHER
    assert effect["causal_relation"]["total_effect"] == 0.0


def test_no_causal_relationship_chosen_over_a_supported_direction_is_withdrawn():
    shares = {"x_level causes y_level": 0.59, "y_level causes x_level": 0.41, causal_choice_check.NEITHER: 0.0}
    reply = ("The direction is not determined at the 95% level, so no causal relationship can be established.\n"
             "No causal relationship exists.\n\nFINAL ANSWER: D")
    found = causal_choice_check.finding(_question("x_level", "y_level"), reply,
                                        [_tool([_relation("x_level causes y_level", shares)])])
    assert found["claim"] == causal_choice_check.NEITHER and found["supported_options"] == ["A"]
    message = causal_choice_check.correction_message(found)
    assert "x_level causes y_level 59%" in message and "not determined at the 95% level" in message
    assert "no evidence that neither causes the other" in message


def test_a_direction_chosen_where_neither_is_most_supported_is_withdrawn():
    shares = {"x_level causes y_level": 0.30, "y_level causes x_level": 0.12, causal_choice_check.NEITHER: 0.58}
    found = causal_choice_check.finding(_question("x_level", "y_level"), "x_level causes y_level.\nFINAL ANSWER: A",
                                        [_tool([_relation(causal_choice_check.NEITHER, shares)])])
    assert found["most_supported"] == causal_choice_check.NEITHER and found["supported_options"] == ["D"]


def test_a_two_way_choice_is_told_the_acyclic_graph_cannot_show_one():
    shares = {"x_level causes y_level": 0.7, "y_level causes x_level": 0.3, causal_choice_check.NEITHER: 0.0}
    found = causal_choice_check.finding(_question("x_level", "y_level"), "Both ways.\nFINAL ANSWER: C",
                                        [_tool([_relation("x_level causes y_level", shares)])])
    assert "cannot show a two-way relation" in causal_choice_check.correction_message(found)


def test_the_supported_choice_and_unrelated_questions_pass():
    shares = {"x_level causes y_level": 0.59, "y_level causes x_level": 0.41, causal_choice_check.NEITHER: 0.0}
    evidence = [_tool([_relation("x_level causes y_level", shares)])]
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: A", evidence) is None
    assert causal_choice_check.finding(_question("p_level", "q_level"), "FINAL ANSWER: D", evidence) is None
    assert causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D", []) is None
    assert causal_choice_check.finding("What is the mean of x_level?", "FINAL ANSWER: 3", evidence) is None


def test_the_latest_result_for_the_pair_decides():
    earlier = _relation(causal_choice_check.NEITHER, {causal_choice_check.NEITHER: 0.6})
    later = _relation("y_level causes x_level", {"y_level causes x_level": 0.7, causal_choice_check.NEITHER: 0.3})
    found = causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D",
                                        [_tool([earlier]), _tool([later])])
    assert found["supported_options"] == ["B"]


def test_a_real_result_reaches_the_check_through_its_tool_message():
    results = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {"focus": ["x_level", "y_level"]})
    found = causal_choice_check.finding(_question("x_level", "y_level"), "FINAL ANSWER: D", [_tool(results)])
    assert found["most_supported"] == "x_level causes y_level" and found["determined"] is True


def test_the_final_letter_is_read_once_for_every_check():
    assert option_check.chosen_letter("I lean to A.\nFINAL ANSWER: **b**") == "B"
    assert option_check.chosen_letter("no letter here") is None


def test_every_answer_check_that_withdraws_a_draft_is_named_to_the_person():
    from typing import get_args, get_type_hints

    from workbench.agent.core_parts.finish import ANSWER_CHECKS
    from workbench.http.responses.agent import AgentMessage

    named = set(get_args(get_type_hints(AgentMessage, include_extras=True)["withdrawn_by"].__args__[0]))
    assert named == {*ANSWER_CHECKS, "number_check"}
