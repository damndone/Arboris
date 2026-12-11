"""qr55-ask-7e702656-20261209 qrdata.106: a confidence interval computed with a hand-typed t critical value.

calculate("3.58 - 1.9954689 * (13.42 / sqrt(68))") is not evidence because 1.9954689 is in no result, so the
rounded bound was withdrawn four times. The withdrawal only said the bound matched no result; the model re-ran the
whole analysis each time and typed the same constant again (53 requests). The withdrawal now names the operand.
"""
import json

import pytest
from scipy import stats

from workbench.agent import numeric_grounding as grounding


def _tool(content, name="inspect_operation_artifact"):
    return {"role": "tool", "name": name, "content": json.dumps({"ok": True, "output": content})}


RESULT = _tool({"mean": 3.583235294117648, "sd": 13.423466692079307, "n": 68})
TYPED = _tool(grounding.calculate([{"label": "lower", "expression": "3.583235294117648 - 1.9954689 * (13.423466692079307 / sqrt(68))"}]),
              name="calculate")
SOURCED = _tool(grounding.calculate([{"label": "se", "expression": "13.423466692079307 / sqrt(68)"}]), name="calculate")


def test_a_number_rounded_from_a_calculation_names_the_operand_no_result_holds():
    lower = grounding.calculate([{"expression": "3.583235294117648 - 1.9954689 * (13.423466692079307 / sqrt(68))"}])
    written = f"{float(lower['results'][0]['value']):.2f}"
    findings = grounding.check(f"The lower bound is {written}.", [RESULT, TYPED])
    assert [finding.text for finding in findings] == [written]
    assert findings[0].unsourced == ("1.9954689",)
    message = grounding.unverified_note(findings, "en")
    assert "1.9954689" in message
    assert "calculate" in message


def test_the_operand_is_named_in_the_users_language_note_too():
    lower = grounding.calculate([{"expression": "3.583235294117648 - 1.9954689 * (13.423466692079307 / sqrt(68))"}])
    written = f"{float(lower['results'][0]['value']):.2f}"
    findings = grounding.check(f"下界为 {written}", [RESULT, TYPED])
    assert "1.9954689" in grounding.unverified_note(findings, "zh")


def test_a_number_from_no_calculation_keeps_the_existing_finding():
    findings = grounding.check("The lower bound is 0.41.", [RESULT, TYPED])
    assert [finding.text for finding in findings] == ["0.41"]
    assert findings[0].unsourced == ()
    assert findings[0].to_dict() == {"text": "0.41", "closest": list(findings[0].closest), "kind": "number"}


def test_a_sourced_calculation_is_still_evidence():
    se = grounding.calculate([{"expression": "13.423466692079307 / sqrt(68)"}])["results"][0]["value"]
    assert grounding.check(f"SE = {float(se):.4f}", [RESULT, SOURCED]) == ()


def test_the_finding_records_the_operand_for_the_audit_trail():
    lower = grounding.calculate([{"expression": "3.583235294117648 - 1.9954689 * (13.423466692079307 / sqrt(68))"}])
    written = f"{float(lower['results'][0]['value']):.2f}"
    finding = grounding.check(f"lower {written}", [RESULT, TYPED])[0]
    assert finding.to_dict()["unsourced_operands"] == ["1.9954689"]


@pytest.mark.parametrize(("expression", "expected"), [
    ("t_critical(0.95, 67)", stats.t.ppf(0.975, 67)),
    ("t_critical(0.99, 10)", stats.t.ppf(0.995, 10)),
    ("z_critical(0.95)", stats.norm.ppf(0.975)),
    ("t_critical(0.9, 68 - 1)", stats.t.ppf(0.95, 67)),
])
def test_the_workbench_computes_two_sided_critical_values(expression, expected):
    value, operands = grounding.evaluate(expression)
    assert value == expected
    assert not any(operand.startswith("0.") for operand in operands)


@pytest.mark.parametrize("expression", [
    "t_critical(0.975, 67)", "t_critical(0.93, 67)", "t_critical(0.95, 67.5)", "t_critical(0.95, 0)",
    "z_critical(0.5 + 0.45)", "t_critical(0.95)", "z_critical(0.95, 3)",
])
def test_a_critical_value_takes_a_conventional_level_and_whole_df(expression):
    with pytest.raises(grounding.CalculationError):
        grounding.evaluate(expression)


def test_an_interval_built_with_the_computed_critical_value_passes_the_check():
    expression = "3.583235294117648 - t_critical(0.95, 67) * (13.423466692079307 / sqrt(68))"
    result = grounding.calculate([{"label": "lower", "expression": expression}])
    value = float(result["results"][0]["value"])
    computed = _tool(result, name="calculate")
    assert grounding.check(f"The lower bound is {value:.3f}.", [RESULT, computed]) == ()


def test_a_typed_critical_value_is_still_not_evidence():
    assert grounding.check("t = 1.9954689", [RESULT, TYPED])[0].text == "1.9954689"
