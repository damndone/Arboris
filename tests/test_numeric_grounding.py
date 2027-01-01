"""Every number the Agent shows must come from a result (agent.numeric_grounding)."""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from workbench.agent import numeric_grounding as grounding
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import ModelRequest, ModelStreamEvent
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry


def _tool(content: object, name: str = "inspect_operation_artifact") -> dict:
    return {"role": "tool", "name": name, "content": json.dumps({"ok": True, "output": content})}


RESULT = _tool({"p_value": 0.098491234, "mean_men": 5.1234, "mean_women": 4.0221, "t": -1.6602})


@pytest.mark.parametrize(
    "reply",
    [
        "p = 0.098",
        "p = 0.0985",
        "p = 0.09849",
        "t 统计量为-1.66",  # Chinese character directly before the number
        "男性平均工资5.12，女性4.02。",
        "p 约为 9.8%",  # a proportion written as a percentage
        "不显著（p > 0.05）",  # a threshold, not a claim about a result
        "在 0.05 的显著性水平下",
        "p 值远低于 0.05",
        "p is well below 0.05",
        "p is less than 0.01",
        "编号 176，3 个检验",  # ordinary identifiers and prose remain exempt
        "GSS 2022 的数据",  # years are prose
    ],
)
def test_correctly_copied_or_rounded_numbers_pass(reply: str) -> None:
    comparisons = {"p 值远低于 0.05", "p is well below 0.05", "p is less than 0.01"}
    if reply in comparisons:
        assert any(f.status == "CONTRADICTED" for f in grounding.check(reply, [RESULT]))
        assert grounding.check(reply, [_tool({"p_value": 0.0008})]) == ()
    else:
        assert grounding.check(reply, [RESULT]) == ()


@pytest.mark.parametrize(
    ("reply", "bad"),
    [
        ("p = 0.099", "0.099"),  # rounded twice: 0.09849 -> 0.0985 -> 0.099
        ("两组差 1.100", "1.100"),  # mental arithmetic (5.1234 - 4.0221 = 1.1013)
        ("系数为0.52", "0.52"),  # invented
        ("p = 0.05", "0.05"),  # a conventional value stated as a result
    ],
)
def test_wrong_rounding_arithmetic_and_invention_are_found(reply: str, bad: str) -> None:
    findings = grounding.check(reply, [RESULT])
    assert [finding.text for finding in findings] == [bad]


def test_a_thin_space_in_a_large_number_is_a_thousands_separator() -> None:
    evidence = [{"role": "tool", "name": "get_model", "content": '{"nobs": 1500}'}]
    assert grounding.check("Sample: 1\u202f500 observations.", evidence) == ()


DESIGN = _tool({"nobs": 60, "k_params": 4, "group_rows": 12, "checks": [
    {"check_id": "design.rows_per_parameter", "summary": "15.0 rows per parameter."}]})


@pytest.mark.parametrize("reply", [
    "每个参数约 15 个观测", "平均每个待估参数有15个观测值", "about 15 observations per parameter", "15 rows per estimated parameter",
    "样本量 60，每个参数约 15 个观测",
])
def test_a_reported_ratio_of_rows_to_parameters_is_not_a_sample_size(reply: str) -> None:
    assert grounding.check(reply, [DESIGN]) == ()


@pytest.mark.parametrize(("reply", "bad", "closest"), [
    ("每个参数约 25 个观测", "25", ("60",)),
    ("about 60 observations per parameter", "60", ("60",)),
    ("每个参数约 12 个观测", "12", ("60",)),
    ("样本量 15", "15", ("60",)),
    ("15 observations", "15", ("60",)),
    ("每组 15 个观测", "15", ("60",)),
])
def test_a_ratio_and_a_sample_size_do_not_support_each_other(reply: str, bad: str, closest: tuple) -> None:
    (finding,) = grounding.check(reply, [DESIGN])
    assert finding.text == bad and finding.closest == closest


def test_findings_name_the_closest_real_values() -> None:
    (finding,) = grounding.check("p = 0.099", [RESULT])
    assert finding.closest[0] == "0.098491234"


def test_signed_estimates_and_interval_endpoints_cannot_ground_the_opposite_sign() -> None:
    evidence = _tool({"estimate": -2.8984771573604062, "lower": -5.310131921282001,
                      "upper": -0.4868223934388114})
    assert grounding.check("Difference = −2.90, interval [−5.31,−.49].", [evidence]) == ()
    findings = grounding.check("Difference = +2.90, interval [−5.31,0.49].", [evidence])
    assert [finding.text for finding in findings] == ["+2.90", "0.49"]
    assert "-2.8984771573604062" in findings[0].closest
    assert [finding.text for finding in grounding.check("p = −.0985", [RESULT])] == ["−.0985"]


def test_signed_zero_still_matches_zero() -> None:
    assert grounding.check("Estimate = −0.00.", [_tool({"estimate": 0.0})]) == ()


def test_an_explicit_comparative_magnitude_does_not_reverse_the_estimate() -> None:
    evidence = _tool({"estimate": -2.8984771573604062})
    assert grounding.check("Estimate = –2.90. The second group averaged 2.90 more days.", [evidence]) == ()
    assert [finding.text for finding in grounding.check("Estimate = 2.90.", [evidence])] == ["2.90"]


def test_the_agents_own_words_and_the_correction_are_not_evidence() -> None:
    messages = [
        RESULT,
        {"role": "assistant", "content": "p = 0.099"},
        {"role": "system", "name": grounding.CHECK_MESSAGE_NAME, "content": "0.099 does not match"},
    ]
    assert [finding.text for finding in grounding.check("p = 0.099", messages)] == ["0.099"]


def test_the_users_own_numbers_are_evidence() -> None:
    messages = [{"role": "user", "content": "用 0.07 作为阈值"}]
    assert grounding.check("阈值 0.07", messages) == ()


def test_a_calculation_counts_only_when_its_operands_come_from_results() -> None:
    honest = _tool(grounding.calculate([{"label": "gap", "expression": "5.1234 - 4.0221"}]), name="calculate")
    assert grounding.check("两组差 1.1013", [RESULT, honest]) == ()
    assert grounding.check("两组差 1.101", [RESULT, honest]) == ()
    assert [f.text for f in grounding.check("两组差 1.100", [RESULT, honest])] == ["1.100"]

    laundered = _tool(grounding.calculate([{"expression": "5.1234 - 3.9"}]), name="calculate")
    assert [f.text for f in grounding.check("两组差 1.2234", [RESULT, laundered])] == ["1.2234"]


def test_a_calculation_verifies_signed_operands() -> None:
    calculated = _tool(grounding.calculate([{"expression": "abs(-1.6602)"}]), name="calculate")
    assert grounding.check("Magnitude = 1.6602", [RESULT, calculated]) == ()
    wrong_sign = _tool(grounding.calculate([{"expression": "5.1234 - (-4.0221)"}]), name="calculate")
    assert [finding.text for finding in grounding.check("Sum = 9.1455", [RESULT, wrong_sign])] == ["9.1455"]


def test_a_recorded_calculation_keeps_its_signed_operand_evidence() -> None:
    old_result = {"results": [{"expression": "abs(-1.6602)", "operands": ["1.6602"], "value": "1.6602"}]}
    assert grounding.check("Magnitude = 1.6602", [RESULT, _tool(old_result, name="calculate")]) == ()


def test_a_calculated_value_carries_no_binary_rounding_noise() -> None:
    # 33.76 - 32.295 is 1.465 in decimal; the double prints 1.4649999999999999,
    # which made the correct reading 1.47 look unsupported.
    result = grounding.calculate([{"label": "gap", "expression": "33.76 - 32.295"}])
    assert result["results"][0]["value"] == "1.465"
    evidence = _tool({"means": [33.76, 32.295]})
    calculated = _tool(result, name="calculate")
    for reading in ("1.465", "1.47", "1.46"):
        assert grounding.check(f"差 {reading}", [evidence, calculated]) == ()
    assert [f.text for f in grounding.check("差 1.48", [evidence, calculated])] == ["1.48"]


def test_calculate_evaluates_arithmetic_and_refuses_anything_else() -> None:
    result = grounding.calculate(
        [
            {"label": "odds ratio", "expression": "exp(0.4312)"},
            {"expression": "(5.1234 - 4.0221) / 4.0221 * 100"},
            {"expression": "2^3"},
            {"expression": "__import__('os')"},
            {"expression": "1 / 0"},
        ]
    )["results"]
    assert float(result[0]["value"]) == pytest.approx(math.exp(0.4312), rel=1e-15, abs=0)
    assert result[0]["operands"] == ["0.4312"]
    assert float(result[1]["value"]) == pytest.approx((5.1234 - 4.0221) / 4.0221 * 100, rel=1e-15, abs=0)
    assert result[2]["value"] == "8.0"
    assert "error" in result[3] and "error" in result[4]


class ScriptedAdapter:
    """Replies in order; a reply that is a dict becomes a tool call."""

    def __init__(self, replies: list[object]) -> None:
        self.replies = replies
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, dict):
            yield ModelStreamEvent.tool_call_delta(request.request_id, reply)
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return
        yield ModelStreamEvent.text_delta(request.request_id, str(reply))
        yield ModelStreamEvent.done(request.request_id)


def _agent(tmp_path: Path, replies: list[object]) -> tuple[AgentCore, ScriptedAdapter, JsonlSessionRepository, AgentEventStream]:
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("s", chain_id="c", role="chain")
    events = AgentEventStream(tmp_path / "workbench")
    tools = ToolRegistry()

    async def result(arguments, context):
        return {"p_value": 0.098491234, "mean_men": 5.1234, "mean_women": 4.0221}

    tools.register(ToolDefinition(tool_id="inspect_result", version="v1", input_schema={"type": "object"}, side_effect="none", handler=result))
    adapter = ScriptedAdapter(replies)
    agent = AgentCore(repository, events, adapter, session_id="s", tools=tools.descriptors(), tool_runtime=tools)
    return agent, adapter, repository, events


INSPECT = {"tool_call_id": "call-1", "tool_id": "inspect_result", "arguments": {}}


def test_a_draft_with_a_wrong_number_is_shown_with_a_warning_and_not_sent_back(tmp_path: Path) -> None:
    """User decision 2026-12-11: over 13 recorded panels the numeric check withdrew 119 drafts, 84 of them already
    right, and changed one graded answer; the person now sees the draft with the unverified numbers marked."""
    agent, adapter, repository, _events = _agent(tmp_path, [INSPECT, "两组差 1.100。"])

    reply = asyncio.run(agent.prompt("差多少"))

    assert reply.startswith("两组差 1.100。")
    assert "Workbench 数字核对" in reply and "1.100" in reply.split("\n\n")[-1]
    final = repository.get_branch("s")[-1].payload
    assert final["numeric_check"]["unverified"][0]["text"] == "1.100"
    assert len(adapter.requests) == 2
    assert not any(e.payload.get("stop_reason") == "revised" for e in repository.get_branch("s"))
    assert [e.payload["content"] for e in repository.get_branch("s") if e.payload.get("role") == "user"] == ["差多少"]


def test_a_correct_reply_is_not_touched(tmp_path: Path) -> None:
    agent, adapter, repository, _events = _agent(tmp_path, [INSPECT, "p = 0.0985"])
    assert asyncio.run(agent.prompt("p?")) == "p = 0.0985"
    assert len(adapter.requests) == 2


def test_hashes_and_identifiers_are_not_numbers() -> None:
    messages = [
        _tool({"run_id": "run-1e99999999", "sha256": "7e4096ab1e999999999", "artifact": "a3.5e2x"}),
        RESULT,
    ]
    assert grounding.check("p = 0.0985", messages) == ()
    assert [f.text for f in grounding.check("值为 3.5", messages)] == ["3.5"]


def test_a_check_that_cannot_run_says_so_instead_of_passing(tmp_path: Path, monkeypatch) -> None:
    agent, _adapter, repository, _events = _agent(tmp_path, [INSPECT, "p = 0.0985"])

    def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(grounding, "check", broken)
    reply = asyncio.run(agent.prompt("p?"))
    assert reply.startswith("p = 0.0985") and "could not check the numbers" in reply
    assert repository.get_branch("s")[-1].payload["numeric_check"] == {"error": "the numeric check could not run"}


INCOME = _tool({"male": 33761.832590660866, "female": 23116.92048788945, "n": 4149, "valid": 2344})


@pytest.mark.parametrize("reply", ["男性 33,762 美元", "男性 33762", "约 34,000 美元", "4149 行中 2344 行有效", "均值 33,761.83"])
def test_large_whole_numbers_are_checked_at_the_precision_written(reply: str) -> None:
    assert grounding.check(reply, [INCOME]) == ()


@pytest.mark.parametrize(("reply", "bad"), [("男性 33,700 美元", "33,700"), ("少了 1805 行", "1805"), ("约 35,000", "35,000")])
def test_wrong_large_whole_numbers_are_found(reply: str, bad: str) -> None:
    assert [finding.text for finding in grounding.check(reply, [INCOME])] == [bad]


TINY_P = _tool({"p_value": 1.983823e-38, "p_adjusted": 3.307411e-38})


@pytest.mark.parametrize(
    "reply",
    [
        "p ≈ 1.984×10⁻³⁸",
        "p ≈ 1.98 × 10^-38",
        "p = 1.984x10^(-38)",
        "p = 2.0e-38",
        "p = 1.98E-38",
        "校正后 ≈ 3.3×10⁻³⁸",
        "adjusted p = 3.307 * 10**-38",
    ],
)
def test_scientific_notation_is_read_as_one_number(reply: str) -> None:
    """Found by the adversarial evaluation: "1.984×10⁻³⁸" was read as 1.984,
    so a correct p-value was shown with a warning not to rely on it."""

    assert grounding.check(reply, [TINY_P]) == ()


@pytest.mark.parametrize(
    ("reply", "bad"),
    [
        ("p ≈ 1.985×10⁻³⁸", "1.985×10⁻³⁸"),
        ("p ≈ 1.984×10⁻³⁷", "1.984×10⁻³⁷"),
        ("p = 3.4 × 10^-38", "3.4 × 10^-38"),
    ],
)
def test_a_wrong_mantissa_or_exponent_is_still_found(reply: str, bad: str) -> None:
    assert [finding.text for finding in grounding.check(reply, [TINY_P])] == [bad]


def test_a_number_read_from_an_image_of_this_turn_says_what_to_compare_it_with() -> None:
    image = {"role": "user", "content": "The person attached the image a.png.", "name": "workbench_attachment", "attachment_image": {"attachment_id": "a"}}
    text = {"role": "user", "content": "The person attached the file b.txt.", "name": "workbench_attachment"}
    asked = {"role": "user", "content": "What does it show?"}
    tool = {"role": "tool", "content": "{}", "name": "get_context"}
    assert grounding.image_in_this_turn([image, text, asked, tool])
    assert not grounding.image_in_this_turn([text, asked])
    assert not grounding.image_in_this_turn([image, asked, {"role": "assistant", "content": "7316"}, {"role": "user", "content": "And the coefficient?"}])
    findings = grounding.check("The image shows 7316.", [image, asked])
    assert findings
    assert "Compare them with the image" in grounding.unverified_note(findings, "en", image=True)
    assert "closest" not in grounding.unverified_note((grounding.Finding("7316", ("2026",)),), "en", image=True)
    assert "do not rely on them" in grounding.unverified_note(findings, "en")


@pytest.mark.parametrize("identifier", ["27600adca2f1", "proposal_27600adca2f1", "27600.5e1x"])
def test_digits_inside_an_identifier_are_not_evidence_for_a_reply_number(identifier):
    """Agent pipeline replay of QRData 381: a random proposal fingerprint 27600adca2... was read as 2760."""
    messages = [{"role": "tool", "content": json.dumps({"proposal_fingerprint": identifier})}]
    assert not grounding.evidence_from_messages(messages).supports(grounding.Decimal("2760"))
    assert grounding.check("The total is 2760 dollars.", messages)


def test_a_number_beside_punctuation_is_still_evidence():
    messages = [{"role": "tool", "content": json.dumps({"total": 2760, "share": "0.25", "label": "n=2760;"})}]
    evidence = grounding.evidence_from_messages(messages)
    assert evidence.supports(grounding.Decimal("2760")) and evidence.supports(grounding.Decimal("0.25"))
    assert not grounding.check("The total is 2760 dollars.", messages)


@pytest.mark.parametrize("reply", ["95% CI: 16.1%–18.3%", "95% CI: 16.1% – 18.3%", "区间 16.1%-18.3%",
                                   "CI 0.1607–0.1834", "CI 0.1607 – 0.1834"])
def test_a_dash_after_a_number_is_a_range_not_a_minus_sign(reply: str) -> None:
    evidence = _tool({"estimate": 0.1721, "lower": 0.16066, "upper": 0.18343})
    assert grounding.check(reply, [evidence]) == ()


def test_a_dash_that_opens_a_number_is_still_its_sign() -> None:
    evidence = _tool({"lower": 0.16066, "upper": 0.18343})
    assert [f.text for f in grounding.check("区间 [−0.1607, 0.1834]", [evidence])] == ["−0.1607"]
    assert [f.text for f in grounding.check("差为 -0.1834。", [evidence])] == ["-0.1834"]


def test_a_dropped_minus_sign_is_named_in_the_warning() -> None:
    """collinear.open.1 (2026-12-07): -3.709 was written as 3.71."""

    evidence = _tool({"price": -3.7091644783360636, "price_with_tax": -3.636238798910445})
    (finding,) = grounding.check("价格系数为 3.71。", [evidence])
    assert "the result is negative, so write it with its minus sign" in grounding.unverified_note([finding], "en")


def _published_result(operation, kind, result):
    ref = {"artifact_id": "a", "operation_record_id": "rec", "sha256": "f" * 64}
    step = {"operation_id": operation, "status": "completed", "artifacts": [
        {"artifact_type": kind, "artifact_id": "a", "evidence_ref": ref, "result": result}]}
    return {"role": "system", "name": "workbench_operation_result", "content": [step]}


def test_threshold_is_not_an_observed_p_value():
    assert not grounding.check("Below the conventional 0.05 significance level.", [RESULT])
    assert grounding.check("The p-value was 0.05.", [RESULT])


@pytest.mark.parametrize("grouped", [True, False])
def test_support_explicit_frequency_math_only_from_one_complete_table(grouped):
    def group(counts):
        return {"filtered_row_count": sum(counts),
                "variables": {"area": {"truncated": False, "missing": 0}},
                "frequencies": [{"variable": "area", "value": str(i), "count": n} for i, n in enumerate(counts)]}
    table = {"operation": "tabulate", "filtered_row_count": 2000}
    if grouped:
        table["groups"] = [dict(group((320, 702)), value="a"), dict(group((520, 458)), value="b")]
    else:
        table.update(group((320, 702, 520, 458)))
    receipt = _published_result("statistical.explore", "statistical_exploration", table)
    reply = "(320 + 702) / 2,000 = 1,022 / 2,000 = 0.511 ≈ 0.51"
    assert not grounding.check(reply, [receipt])
    assert not grounding.check("320 / 2,000 = 0.16\nAnswer: 0.16", [receipt])
    assert not grounding.check("320 / 2,000 = 0.16\n0.16", [receipt])
    for wrong in ("320 / 2,000 = 0.17", "(320 + 320) / 2,000 = 0.32",
                  "320 / 1000 = 0.32", reply + "\nUnrelated p = 0.511"):
        assert grounding.check(wrong, [receipt])
    assert grounding.check(reply, [receipt, {"role": "user", "content": "new topic"}])
    receipt["content"][0]["status"] = "failed"
    assert grounding.check(reply, [receipt])


def test_paired_interval_requires_named_reverse_order_and_both_exchanged_bounds():
    row = {"difference": "score_before minus score_after", "means": {"score_before": 7.1, "score_after": 8.33},
           "effect_size": {"effect_size_name": "mean_paired_difference", "value": -1.23},
           "confidence_interval": {"estimate": -1.23, "lower": -1.65, "upper": -0.81, "level": 0.95,
                                   "of": "mean paired difference (first minus second)"}}
    receipt = _published_result("test.evidence", "workflow_capability_result", {"results": [row]})
    text = "Paired mean difference (after − before): +1.23\n95% CI: [+0.81, +1.65]"
    assert not grounding.check(text, [receipt])
    for wrong in (text.replace("after − before", "before − after"), text.replace("+1.65", "+1.66"),
                  text.replace("95%", "90%"), text + "\nAnother coefficient: +1.23"):
        assert grounding.check(wrong, [receipt])


def test_paired_reversal_in_prose_requires_both_orders_and_a_matching_confidence_level():
    row = {"difference": "cost_early minus cost_late", "means": {"cost_early": 7.1, "cost_late": 8.33},
           "effect_size": {"effect_size_name": "mean_paired_difference", "value": -1.23},
           "confidence_interval": {"estimate": -1.23, "lower": -1.65, "upper": -0.81, "level": 0.95,
                                   "of": "mean paired difference (first minus second)"}}
    receipt = _published_result("test.evidence", "workflow_capability_result", {"results": [row]})
    text = ("Paired means (cost_early − cost_late) were −1.23, with a 95% CI of [−1.65, −0.81]. "
            "Equivalently, a late-minus-early CI of [0.81, 1.65] excludes zero.")
    assert not grounding.check(text, [receipt])
    for wrong in (text.replace("late-minus-early", "early-minus-late"), text.replace("1.65]", "1.66]"),
                  text.replace("95%", "90%"), text.replace("0.81, 1.65", "1.65, 0.81"),
                  text.replace("cost_early", "risk_early"), text + " Another effect: 0.81."):
        assert grounding.check(wrong, [receipt]), "Only verify the interval attached to the same paired difference"


def test_verify_separate_sum_fraction_and_rounding_with_one_complete_table():
    counts = (720, 555, 725)
    table = {"operation": "tabulate", "filtered_row_count": sum(counts),
             "variables": {"area": {"truncated": False, "missing": 0}},
             "frequencies": [{"variable": "area", "value": str(i), "count": n} for i, n in enumerate(counts)]}
    receipt = _published_result("statistical.explore", "statistical_exploration", table)
    reply = ("720 + 555 = 1,275 visits\n\nProbability = 1,275 / 2,000 = 0.6375 (= 63.75% exactly).\n\n"
             "Rounded to the nearest hundredth: 0.64\n\nFINAL ANSWER: 0.64")
    assert not grounding.check(reply, [receipt])
    expanded = reply.replace(" (= 63.75% exactly)", "").replace("0.64\n", "0.64 (about 64%; exact 63.75%)\n")
    assert not grounding.check(expanded, [receipt])
    for wrong in (expanded.replace("63.75%", "63.8%"), expanded.replace("64%", "63%"),
                  expanded.replace("exact", "tax"), reply.replace("720 + 555", "720 + 720"), reply.replace("1,275", "1,274"),
                  reply.replace("63.75%", "63.76%"), reply.replace("0.64", "0.63"),
                  reply.replace("2,000", "2,500"), reply + "\nUnrelated coefficient = 0.64",
                  "Different estimate: 0.64\n" + reply):
        assert grounding.check(wrong, [receipt])
    table["variables"]["area"]["truncated"] = True
    assert grounding.check(reply, [receipt])


def test_verify_partitions_without_counting_a_repeated_group_key_as_an_observation():
    def group(key, left, right):
        n = left + right
        return {"value": key, "filtered_row_count": n,
                "region": {"distinct": 1, "truncated": False, "missing": 0},
                "result": {"distinct": 2, "truncated": False, "missing": 0},
                "frequencies": [
                    {"variable": "region", "value": key, "count": n},
                    {"variable": "result", "value": "left", "count": left},
                    {"variable": "result", "value": "right", "count": right}]}
    table = {"operation": "tabulate", "group_by": "region", "filtered_row_count": 2000,
             "groups": [group("a", 702, 320), group("b", 520, 458)]}
    receipt = _published_result("statistical.explore", "statistical_exploration", table)
    text = "Probability = 702 / 2,000 = **0.351**\n\nRounded: **0.351**\n\nFINAL ANSWER: 0.351"
    assert not grounding.check(text, [receipt])
    assert grounding.check("(1022 + 702) / 2,000 = 0.862", [receipt])
    for patch in ({"count": 1000}, {"value": "b"}, {"variable": "other"}):
        table["groups"][0]["frequencies"][0] = {"variable": "region", "value": "a", "count": 1022, **patch}
        assert grounding.check(text, [receipt])


def test_scale_is_part_of_the_claim_and_arithmetic_cannot_create_percentage_operands():
    evidence = _tool({"rate": 0.03691})
    assert not grounding.check("Rate = 3.691%.", [evidence])
    assert grounding.check("Estimate = 3.691.", [evidence])
    calc = _tool(grounding.calculate([{"expression": "3.691 + 2"}]), name="calculate")
    assert grounding.check("Result = 5.691.", [evidence, calc])


def test_derived_rates_need_the_same_verified_calculation_and_supplied_counts():
    user = {"role": "user", "content": "Group A had 13 of 43 and group B had 23 of 76."}
    calc = _tool(grounding.calculate([{"expression": "(13/43) - (23/76)"}]), name="calculate")
    assert not grounding.check("13 / 43 = 0.30233 and 23 / 76 = 30.263%.", [user, calc])
    assert grounding.check("13 / 43 = 0.30233.", [calc])
    assert grounding.check("13 / 76 = 0.30233.", [user, calc])
    assert grounding.check("Coefficient = 0.30233.", [user, calc])
    later = {"role": "user", "content": "There were 43 sessions."}
    assert grounding.check("13 / 43 = 0.30233.", [user, later, calc])
    assert grounding.check("13 / 43 = 0.30233.", [user, calc, later])
    altered = json.loads(calc["content"])["output"]
    altered["results"][0]["value"] = "8.74"
    assert grounding.check("13 / 43 = 0.30233.", [user, _tool(altered, name="calculate")])


def test_verified_table_share_and_percent_are_bound_to_one_cell_and_population():
    table = {"operation": "tabulate", "filtered_row_count": 400,
             "variables": {"zone": {"truncated": False, "missing": 0}},
             "frequencies": [{"variable": "zone", "value": str(i), "count": n}
                             for i, n in enumerate((25, 375))]}
    msg = _published_result("statistical.explore", "statistical_exploration", table)
    reply = "25 / 400 = **0.0625** (i.e., 6.25%)"
    assert not grounding.check(reply, [msg])
    assert grounding.check(reply.replace("6.25%", "6.26%"), [msg])
    assert grounding.check(reply.replace("400", "360"), [msg])
    table["frequency_weight"] = "people"
    assert grounding.check(reply, [msg])


def _descriptive_conversation():
    return [
        {"role": "user", "content": "Explain the histograms."},
        {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "output": {
            "coefficients": [{"term": name, "estimate": value, "std_error": 0.0213}
                             for name, value in (("educ", -0.1207), ("exper", 0.0249))]}})},
        {"role": "tool", "name": "inspect_artifact_preview", "content": json.dumps({"ok": True, "output": {"columns": {
            "educ": {"mean": 13.441658, "std": 2.056266, "min": 8.0, "skewness": 0.073786},
            "exper": {"mean": 10.812436, "std": 4.804971, "min": 0.0, "skewness": -0.077134}}}})},
    ]


@pytest.mark.parametrize(("header", "row", "flagged"), [
    ("Variable | Mean | Std. dev. | Min | Skewness", "`educ` | 13.44 | 2.056 | 8.0 | 0.0738", []),
    ("变量 | 均值 | 标准差 | 最小值 | 偏度", "exper | 10.81 | 4.805 | 0.0 | −0.0771", []),
    ("Variable | Mean | Std. dev.", "educ | 10.81 | 2.056", ["educ: 10.81"]),
    ("Variable | Mean | Std. dev.", "educ | 2.056 | 13.44", ["educ: 2.056", "educ: 13.44"]),
    ("Term | Coefficient | Std. error", "educ | 13.44 | 0.0213", ["educ: 13.44"]),
    ("Term | Effect", "educ | 13.44", ["educ: 13.44"]),
])
def test_a_descriptive_column_is_checked_against_the_variables_own_statistic(header, row, flagged):
    columns = header.count("|") + 1
    reply = f"| {header} |\n|{'---|' * columns}\n| {row} |"
    assert [finding.text for finding in grounding.check(reply, _descriptive_conversation())] == flagged
