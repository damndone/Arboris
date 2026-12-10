"""Answer checks that ask the Agent to choose a period and a convention against the question.

Panel qr55-ask-4684a355 and two exploratory rounds: 380 and 381 answered from the pre-treatment columns of a
treated-versus-control comparison, and 403 from the reachable-only closeness where the question sums over all
other nodes, each with a protocol rule saying otherwise. A sweep of 578 recorded sessions fired the period check
ten times, all on those wrong answers.
"""
import json

from tests.test_network_centrality import _matrix_frame, _matrix_options
from workbench.agent import convention_field_check, period_check
from workbench.network_analysis import network_centrality

ASK = ("The data hold fullBefore, fullAfter, partBefore and partAfter for each restaurant.\n"
       "What is the difference in the proportion of full-time employees in NJ and PA?")
SCHEMA = {"role": "tool", "content": json.dumps({"data_schema": {"columns": [
    {"name": name} for name in ("location", "fullbefore", "fullafter", "partbefore", "partafter")]}})}


def _calls(*columns):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"tool_id": "run_operation", "arguments": {"changes": {"steps": [{"spec": {"inputs": list(columns)}}]}}}]}


def test_an_answer_resting_on_the_earlier_period_is_asked_which_period_the_question_means():
    found = period_check.finding(ASK, "NJ minus PA is -0.057.\n\nFINAL ANSWER: -0.057",
                                 [SCHEMA, _calls("fullbefore", "partbefore")])
    assert found["earlier_read"] == ["fullbefore", "partbefore"] and found["later_unread"] == ["fullafter", "partafter"]
    assert "reads the outcome after treatment" in period_check.correction_message(found)


def test_both_periods_read_but_the_earlier_answered_is_asked_too():
    reply = "Using the before period: NJ 0.30, PA 0.31.\n\nFINAL ANSWER: -0.013"
    assert period_check.finding(ASK, reply, [SCHEMA, _calls("fullbefore", "partbefore", "fullafter", "partafter")])


def test_no_question_when_the_ask_names_a_period_or_the_answer_is_the_later_one():
    assert period_check.finding(ASK.replace("employees in NJ", "employees before the increase in NJ"),
                                "FINAL ANSWER: -0.057", [SCHEMA, _calls("fullbefore", "partbefore")]) is None
    assert period_check.finding(ASK, "After the increase NJ is 0.320 and PA 0.272.\n\nFINAL ANSWER: 0.048",
                                [SCHEMA, _calls("fullafter", "partafter")]) is None


def test_no_question_without_columns_measured_in_two_periods():
    schema = {"role": "tool", "content": json.dumps({"columns": ["prefix", "poster", "price_before"]})}
    assert period_check.paired_columns(period_check.column_names([schema])) == {}
    assert period_check.finding(ASK, "before: 3\n\nFINAL ANSWER: 3", [schema, _calls("price_before")]) is None


def test_pre_and_post_columns_pair_only_as_separate_words():
    names = {"pre_score", "post_score", "prestige", "postcode"}
    assert period_check.paired_columns(names) == {"score|pre": {"early": "pre_score", "late": "post_score"}}


QUESTION = ("The closeness of a node is calculated as the reciprocal of the sum of the length of the shortest paths "
            "between the node and all other nodes in the graph. What is the closeness of the GUADAGNI family?")


def _network_result():
    result = network_centrality(_matrix_frame(), _matrix_options(nodes=["GUADAGNI"]))
    return [{"role": "user", "content": "The Workbench executed it.\nResults (the same public view): "
                                         + json.dumps([{"step_id": "s", "result": result}])}]


def test_a_disconnected_network_declares_its_closeness_conventions_and_a_connected_one_does_not():
    import pandas as pd

    from tests.test_network_centrality import MARRIAGES

    result = network_centrality(_matrix_frame(), _matrix_options())
    assert result["conventions"]["closeness"][-1] == "closeness_unreachable_at_n"
    connected = network_centrality(pd.DataFrame(MARRIAGES, columns=["from", "to"]),
                                   {"input_form": "edge_list", "source_column": "from", "target_column": "to"})
    assert "conventions" not in connected


def test_an_answer_from_one_of_disagreeing_conventions_is_shown_all_of_them_beside_the_question():
    found = convention_field_check.finding(QUESTION, "1/30.\n\nFINAL ANSWER: 0.033", _network_result())
    assert (found["quantity"], found["used"]) == ("closeness", "closeness")
    assert round(found["values"]["closeness_unreachable_at_n"], 3) == 0.022
    message = convention_field_check.correction_message(found)
    assert "all other nodes in the graph" in message and "closeness_unreachable_at_n = 0.0217" in message


def test_no_question_when_no_result_declares_conventions_or_the_answer_matches_none():
    plain = [{"role": "tool", "content": json.dumps({"nodes": [{"closeness": 0.0333, "closeness_normalized": 0.47}],
                                                     "definitions": {"closeness": "x"}})}]
    assert convention_field_check.finding(QUESTION, "FINAL ANSWER: 0.033", plain) is None
    assert convention_field_check.finding(QUESTION, "FINAL ANSWER: 0.987", _network_result()) is None


def test_an_answer_listed_under_the_earlier_period_of_two_is_asked_about():
    """Exploratory round 638d5b25 (380): both periods shown, the final answer taken from the earlier one."""
    reply = ("Before the increase:\n- Difference (NJ - PA): -0.013\n\nAfter the increase:\n- Difference: 0.048\n\n"
             "The baseline difference is the standard measure.\n\n**FINAL ANSWER: -0.013**")
    assert period_check.answer_period(reply) == "earlier"
    found = period_check.finding(ASK, reply, [SCHEMA, _calls("fullbefore", "partbefore", "fullafter", "partafter")])
    assert found["answer_period"] == "earlier"


def test_an_answer_that_never_says_its_period_is_asked_to_say_it():
    """Exploratory round 638d5b25 (381): both periods read, the earlier value answered, no period named."""
    reply = "The difference in the proportion is -0.067.\n\nFINAL ANSWER: -0.067"
    found = period_check.finding(ASK, reply, [SCHEMA, _calls("fullbefore", "partbefore", "fullafter", "partafter")])
    assert found["answer_period"] == "unstated"
    assert "does not say which period" in period_check.correction_message(found)


def test_an_answer_placed_under_the_later_period_passes():
    reply = "Before: NJ 0.30, PA 0.31.\nAfter the increase the difference is 0.048.\n\nFINAL ANSWER: 0.048"
    assert period_check.answer_period(reply) == "later"
    assert period_check.finding(ASK, reply, [SCHEMA, _calls("fullbefore", "fullafter")]) is None
