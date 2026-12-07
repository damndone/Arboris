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


def test_a_draft_with_a_wrong_number_is_withdrawn_and_rewritten(tmp_path: Path) -> None:
    agent, adapter, repository, events = _agent(tmp_path, [INSPECT, "p 值为 0.099。", "p 值为 0.098。"])

    reply = asyncio.run(agent.prompt("男女工资有差别吗"))

    assert reply == "p 值为 0.098。"
    assistant = [e.payload for e in repository.get_branch("s") if e.payload.get("role") == "assistant"]
    assert assistant[-2]["stop_reason"] == "revised"
    assert assistant[-2]["numeric_check"]["unverified"][0]["text"] == "0.099"
    assert assistant[-1]["stop_reason"] == "stop" and "numeric_check" not in assistant[-1]
    correction = adapter.requests[-1].messages[-1]
    assert correction["name"] == grounding.CHECK_MESSAGE_NAME and "0.099" in correction["content"]
    # A new user turn: DeepSeek's thinking mode refuses a second answer inside
    # a turn that used tools unless its private reasoning is sent back.
    assert correction["role"] == "user"
    # Never shown as something the user said.
    assert [e.payload["content"] for e in repository.get_branch("s") if e.payload.get("role") == "user"] == ["男女工资有差别吗"]
    assert "numeric_check" in [event.event_type for event in events.replay("s")]


def test_a_rewrite_that_still_fails_is_shown_with_a_warning(tmp_path: Path) -> None:
    agent, adapter, repository, _events = _agent(tmp_path, [INSPECT, "两组差 1.100。", "两组差 1.100。"])

    reply = asyncio.run(agent.prompt("差多少"))

    assert reply.startswith("两组差 1.100。")
    assert "Workbench 数字核对" in reply and "1.100" in reply.split("\n\n")[-1]
    final = repository.get_branch("s")[-1].payload
    assert final["numeric_check"]["unverified"][0]["text"] == "1.100"
    assert len(adapter.requests) == 3  # one inspection, one draft, one rewrite: never a loop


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


def test_a_dropped_minus_sign_is_named_and_a_copied_number_is_only_rounded() -> None:
    """collinear.open.1 (2026-12-07): -3.709 was written as 3.71; the reply was withdrawn, and the Agent
    called calculate on the bare constants and rewrote the whole summary until its request budget ran out."""

    evidence = _tool({"price": -3.7091644783360636, "price_with_tax": -3.636238798910445})
    (finding,) = grounding.check("价格系数为 3.71。", [evidence])
    text = grounding.correction_message([finding])
    assert "the result is negative, so write it with its minus sign" in text
    assert "rounded and never recalculated" in text
    assert "changing only the numbers listed above" in text
