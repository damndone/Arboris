"""Every number the Agent shows must come from a result.

A language model rounds and subtracts in its head, and sometimes gets it
wrong (0.09849 written as 0.099, 5.123 - 4.022 written as 1.100). Prompting
alone cannot rule that out, so the rule is enforced here:

- ``calculate`` does arithmetic on result values in code: differences,
  ratios, percentages, exp/log. The model quotes its value.
- ``check`` runs before a reply is shown. Every decimal number in the reply
  must equal some number the model was given -- a tool result, a server
  record, the user's own words, or a ``calculate`` value whose operands are
  themselves supported -- rounded correctly to the digits and sign written. A
  reply that fails goes back to the model once with the offending numbers and the
  closest real values (``correction_message``); if the rewrite still fails,
  the reply is shown with a visible warning naming the unverified numbers
  (``unverified_note``). Nothing is silently rewritten.

Explicit sample sizes, observation counts and participant counts are checked
as exact integers. Their evidence is still a bag of values, without a field
or result-owner binding. Other whole numbers below 1,000 and years are not
checked: counts of tests, levels and codes are too often legitimate prose.
"""

from __future__ import annotations

import ast
import bisect
import heapq
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from .bounds import head

CHECK_MESSAGE_NAME = "numeric_check"
# Written by agent/compaction.py for a summary whose numbers were not all supported.
UNVERIFIED_SUMMARY_NAME = "context_compaction_unverified"
CALCULATE_TOOL_ID = "calculate"
MAX_REPAIRS = 1

# ASCII-only boundaries: in Python's Unicode regex a Chinese character is a
# word character, so "系数为0.099" would otherwise hide the number.
# A number may be written in scientific notation as a statistician would:
# 1.984×10⁻³⁸, 1.98 × 10^-38, 3.3*10**-38 -- one number, not "1.984".
_REPLY_NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"(?P<number>(?P<mantissa>(?:(?<![\d%‰])(?<![\d%‰]\s)[+−–-])?(?:(?:\d{1,3}(?:[,\u00a0\u2009\u202f]\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+−-]?\d+)?)"
    r"(?:\s*[×xX*·]\s*10\s*(?:"
    r"(?P<superscript>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
    r"|(?:\^|\*\*)\s*\(?\s*(?P<exponent>[-+−]?\d+)\s*\)?"
    r"))?)"
    r"(?![A-Za-z0-9_]|\.\d)"
)
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺−", "0123456789-+-")
# Other whole numbers are checked from here up: smaller ones are too often
# prose ("3 tests", "the 5% level", "1 = male"). Years are prose too.
_MIN_CHECKED_INTEGER = 1000
_YEARS = range(1900, 2101)
_COUNT_BEFORE = re.compile(
    r"(?:样本(?:量|人数)?|观测(?:数|数量)|参与者(?:人数|数量)|受试者(?:人数|数量)|人数"
    r"|\bsample\s+size|\bnumber\s+of\s+(?:observations|participants)|\bn\s*[=:])"
    r"\s*(?:为|是|有|共|is|was|were|[=:：])?\s*$",
    re.IGNORECASE,
)
_COUNT_AFTER = re.compile(
    r"^\s*(?:(?:个|名)\s*)?(?:观测(?:值)?|样本|参与者|受试者"
    r"|(?:observations?|participants?|subjects?)\b)",
    re.IGNORECASE,
)
# Report sample sizes are commonly labeled before the value, including in
# headings and in the deterministic draft's fit summary.
_REPORT_COUNT_BEFORE = re.compile(
    r"\b(?:nobs|n_obs|n)\s*[=:：]\s*$|\bsample\s+(?:size|of)\s*(?:[:=：]|of)?\s*$",
    re.IGNORECASE,
)
_REPORT_COUNT_LABEL_END = r"(?:\s*\(\s*n(?:_?obs)?\s*\))?\s*(?:[=:：]|(?:is|was|were|of)\b)?\s*$"
_REPORT_ROWS_BEFORE = re.compile(r"(?:\b(?:observations?|rows)|观测(?:数|数量))" + _REPORT_COUNT_LABEL_END, re.IGNORECASE)
_REPORT_ROWS_AFTER = re.compile(r"^(?:(?:panel\s+|complete-case\s+)?observations?\b|rows?\b|(?:个\s*)?观测(?:值)?)",
                                re.IGNORECASE)
_REPORT_UNITS_BEFORE = re.compile(
    r"(?:\b(?:unit\s+count|number\s+of\s+(?:panel\s+)?units)|(?:^|[:·#])\s*units)" + _REPORT_COUNT_LABEL_END,
    re.IGNORECASE,
)
_REPORT_UNITS_AFTER = re.compile(r"^(?:panel\s+)?units?\b", re.IGNORECASE)
_REPORT_FIT_BEFORE = re.compile(r"\b(?:fit(?:ted)?|estimated)\s+(?:on|using)\s*$|\b(?:model|fit)\s+used\s*$", re.IGNORECASE)
# Significance levels and coverage people state without citing a result;
# exempt only where the wording shows they are thresholds ("p < 0.05",
# "the 0.05 level", "α = 0.05").
_CONVENTIONAL = frozenset(Decimal(value) for value in ("0.001", "0.01", "0.05", "0.1", "0.10", "0.9", "0.90", "0.95", "0.99"))
_THRESHOLD_BEFORE = re.compile(
    r"(?:[<>≤≥＜＞]|α|alpha|显著性水平|低于|高于|小于|大于|超过|不到|不足|below|above|under|over|exceeds?|than)\s*=?\s*$",
    re.IGNORECASE,
)
_THRESHOLD_AFTER = re.compile(r"^\s*(?:的)?\s*(?:水平|显著性水平|level|significance)", re.IGNORECASE)
# An unsigned quantity in "4.91 points lower" states the magnitude only.
_MAGNITUDE_AFTER = re.compile(
    r"^\s*%?\s*(?:(?:percentage points?|points?|days?|hours?|years?|dollars?|units?)\s+)?"
    r"(?:more|fewer|less|lower|higher)\b",
    re.IGNORECASE,
)
_MAGNITUDE_BEFORE = re.compile(
    r"(?:下降|降低|减少|减小|下跌|回落|少了|\b(?:decreas|declin|reduc)(?:e|es|ed)\s+(?:by\s+)?"
    r"|\b(?:falls?|fell|drops?|dropped)\s+(?:by\s+)?|\blower\s+by\s+)"
    r"(?:了|约为|约|大约|大概|approximately|about|roughly|\*|\s)*"
    r"(?:\d+(?:\.\d+)?\s*\**\s*(?:–|—|-|~|～|到|至|to)\s*(?:\*|\s)*)?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Finding:
    """A reply number no result supports, with the closest real values.

    ``kind == "group_comparison"``: the reply compares groups of a by-group
    result without citing the group-difference test (``text`` names the
    groups, ``closest`` the test's statistics and p-values).
    """

    text: str
    closest: tuple[str, ...] = ()
    kind: Literal["number", "group_comparison"] = "number"
    unsourced: tuple[str, ...] = ()
    closest_omitted: int = 0

    def to_dict(self) -> dict[str, Any]:
        record = {"text": self.text, "closest": list(self.closest), "kind": self.kind}
        if self.closest_omitted:
            record["closest_omitted"] = self.closest_omitted
        if self.unsourced:
            record["unsourced_operands"] = list(self.unsourced)
        return record


class Evidence:
    """The numbers a reply may use, sorted for window lookups."""

    def __init__(self, values: Iterable[Decimal], unsourced: Sequence[tuple[Decimal, tuple[str, ...]]] = ()) -> None:
        unique = sorted({value for value in values if value.is_finite()})
        self._values = unique
        self._floats = [float(value) for value in unique]
        self.unsourced_calculations = tuple(unsourced)

    def unsourced_operands(self, value: Decimal) -> tuple[str, ...]:
        """Operands no result holds, of the calculations ``value`` reads as."""
        quantum = Decimal(1).scaleb(value.as_tuple().exponent)
        named: list[str] = []
        for calculated, operands in self.unsourced_calculations:
            if _rounds_to(calculated, quantum, value) or _rounds_to(calculated * 100, quantum, value):
                named.extend(operand for operand in operands if operand not in named)
        return tuple(named)

    def __len__(self) -> int:
        return len(self._values)

    def supports(self, value: Decimal) -> bool:
        quantum = Decimal(1).scaleb(value.as_tuple().exponent)
        if value == value.to_integral_value() and value.as_tuple().exponent >= 0 and value != 0:
            # 34,000 is written to the thousand: trailing zeros set the precision.
            digits = str(int(value))
            quantum = Decimal(1).scaleb(len(digits) - len(digits.rstrip("0")))
        for candidate in self._window(value, quantum):
            if _rounds_to(candidate, quantum, value):
                return True
            if _rounds_to(candidate * 100, quantum, value):  # 0.0985 → 9.85%
                return True
        return False

    def supports_integer(self, value: Decimal) -> bool:
        """Exact value presence, without rounding, percentage scaling or field binding."""
        index = bisect.bisect_left(self._values, value)
        return value == value.to_integral_value() and index < len(self._values) and self._values[index] == value

    def closest(self, value: Decimal, limit: int = 2) -> tuple[str, ...]:
        if not self._values:
            return ()
        target = float(value)
        index = bisect.bisect_left(self._floats, target)
        nearby = self._values[max(index - limit, 0): index + limit]
        ranked = heapq.nsmallest(limit, nearby, key=lambda candidate: abs(float(candidate) - target))
        return tuple(_plain(candidate) for candidate in ranked)

    def _window(self, value: Decimal, quantum: Decimal) -> list[Decimal]:
        found: list[Decimal] = []
        for scale in (Decimal(1), Decimal(100)):
            low = float((value - quantum) / scale)
            high = float((value + quantum) / scale)
            start = bisect.bisect_left(self._floats, low)
            stop = bisect.bisect_right(self._floats, high)
            found.extend(self._values[start:stop])
        return found


def _rounds_to(candidate: Decimal, quantum: Decimal, value: Decimal) -> bool:
    try:
        return (
            candidate.quantize(quantum, rounding=ROUND_HALF_UP) == value
            or candidate.quantize(quantum, rounding=ROUND_HALF_EVEN) == value
        )
    except InvalidOperation:
        return False


def _plain(value: Decimal) -> str:
    text = format(value.normalize(), "f") if abs(value.adjusted()) < 12 else str(value)
    return text


def _decimal(text: str) -> Decimal | None:
    try:
        value = Decimal(re.sub(r"[,\u00a0\u2009\u202f]", "", text).replace("−", "-").replace("–", "-"))
    except (InvalidOperation, ArithmeticError):
        return None
    if not value.is_finite() or not -400 < value.adjusted() < 400:
        return None
    return value


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


def evidence_from_messages(messages: Sequence[Mapping[str, Any]]) -> Evidence:
    """Every number the model was given, except its own words.

    The Agent's replies are not evidence (a wrong number must not certify
    itself on the next turn), nor is a numeric-check correction, which quotes
    the wrong numbers it rejects. A ``calculate`` value counts only when every
    decimal operand it used is itself supported.
    """

    values: list[Decimal] = []
    calculations: list[Mapping[str, Any]] = []
    for message in messages:
        # An unverified conversation summary kept numbers that the messages it
        # replaced did not support; it must not certify them later.
        if message.get("role") == "assistant" or message.get("name") in {CHECK_MESSAGE_NAME, UNVERIFIED_SUMMARY_NAME}:
            continue
        text = _content_text(message.get("content"))
        if message.get("role") == "tool" and message.get("name") == CALCULATE_TOOL_ID:
            calculations.extend(_calculation_records(text))
            continue
        values.extend(value for match in _REPLY_NUMBER.finditer(text) if (value := _reply_value(match)) is not None)
    evidence = Evidence(values)
    unsourced: list[tuple[Decimal, tuple[str, ...]]] = []
    for record in calculations:
        written = record.get("operands") or ()
        expression = record.get("expression")
        # Old receipts stored only the constant's unsigned token.
        if isinstance(expression, str) and "-" in expression and all(not str(token).startswith("-") for token in written):
            try:
                _, written = evaluate(expression)
            except (CalculationError, OverflowError):
                continue
        operands = [_decimal(str(operand)) for operand in written]
        value = _decimal(str(record.get("value")))
        if all(operand is not None and (operand == operand.to_integral_value() or evidence.supports(operand)) for operand in operands):
            if value is not None:
                values.append(value)
                evidence = Evidence(values)
        elif value is not None:
            missing = tuple(str(text) for text, operand in zip(written, operands)
                            if operand is not None and operand != operand.to_integral_value()
                            and not evidence.supports(operand))
            if missing:
                unsourced.append((value, missing))
    return Evidence(values, unsourced)


def _calculation_records(text: str) -> list[Mapping[str, Any]]:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return []
    output = payload.get("output") if isinstance(payload, Mapping) else None
    results = output.get("results") if isinstance(output, Mapping) else None
    return [item for item in results or () if isinstance(item, Mapping)]


def _reply_value(match: re.Match[str]) -> Decimal | None:
    mantissa = _decimal(match.group("mantissa"))
    power = match.group("superscript") or match.group("exponent")
    if mantissa is None or not power:
        return mantissa
    try:
        exponent = int(power.translate(_SUPERSCRIPT).replace(" ", ""))
    except ValueError:
        return None
    if abs(exponent) > 400:
        return None
    # scaleb keeps the written digits: 1.984×10⁻³⁸ is checked to 1e-41.
    return mantissa.scaleb(exponent)


def _is_threshold(text: str, start: int, end: int, value: Decimal) -> bool:
    if value not in _CONVENTIONAL:
        return False
    return bool(_THRESHOLD_BEFORE.search(text[max(start - 12, 0):start]) or _THRESHOLD_AFTER.match(text[end:end + 12]))


def report_sample_size_labels(text: str, start: int, end: int, *, bound: bool = False) -> set[str]:
    """Find explicit sample-size labels next to a literal or bound value."""
    before = text[max(0, start - 64):start].rstrip(" *_`\t\r\n")
    after = text[end:end + 64].lstrip(" *_`\t\r\n")
    labels: set[str] = set()
    if _REPORT_COUNT_BEFORE.search(before) or _COUNT_BEFORE.search(before) or _COUNT_AFTER.match(after):
        labels.add("sample")
    if _REPORT_ROWS_BEFORE.search(before) or _REPORT_ROWS_AFTER.match(after):
        labels.add("rows")
    # "Units" can also be the scale of a coefficient. With a trailing label,
    # require a count marker or explicit estimation/sample wording.
    if _REPORT_UNITS_BEFORE.search(before) or (_REPORT_UNITS_AFTER.match(after)
            and (bound or labels or _REPORT_FIT_BEFORE.search(before))):
        labels.add("units")
    return labels


def has_report_sample_size_literal(text: str) -> bool:
    return report_sample_size_literal(text) is not None


def report_sample_size_literal(text: str) -> str | None:
    """The line around the first written number that reads as a sample size."""
    for match in _REPLY_NUMBER.finditer(text):
        if report_sample_size_labels(text, match.start(), match.end()):
            start = text.rfind("\n", 0, match.start()) + 1
            end = text.find("\n", match.end())
            line = text[start:end if end != -1 else len(text)].strip()
            return line if len(line) <= 160 else line[:157] + "..."
    return None


_POINT_UNIT = re.compile(r"^\s*(?:个百分点|percentage[ -]points?\b)", re.I)


def _probability_claim(reply, messages):
    """Directional wording applies only to the one recorded effect of this question."""
    if not re.search(r"个百分点|percentage[ -]points?", reply, re.I):
        return None
    effects = {}
    for message in reversed(messages):
        if message.get("role") == "user" and not message.get("name"):
            break
        if message.get("role") != "system" or message.get("name") != "workbench":
            continue
        content = message.get("content")
        if not isinstance(content, str) or '"post_estimation_results"' not in content:
            continue
        try:
            receipt = json.loads(content)
        except ValueError:
            continue
        if not isinstance(receipt, dict) or receipt.get("status") != "completed":
            continue
        outputs = receipt.get("outputs")
        products = outputs.get("post_estimation_results") if isinstance(outputs, dict) else None
        if not isinstance(products, list):
            continue
        for item in products:
            if (isinstance(item, dict) and item.get("operation_id") == "postestimation.discrete_change"
                    and item.get("artifact_type") == "post_estimation"
                    and isinstance(item.get("run_id"), str) and isinstance(item.get("artifact_id"), str)):
                effects[item.get("run_id"), item["artifact_id"]] = item.get("result")
    else:
        return None
    if len(effects) != 1:
        return None
    result = next(iter(effects.values()))
    if (not isinstance(result, dict) or result.get("operation") != "discrete_change"
            or result.get("scale") != "response_probability" or type(result.get("estimate")) not in (float, int)):
        return None
    estimate = _decimal(str(result["estimate"]))
    names = [re.escape(n) for n in (result.get("outcome_event_label"), result.get("outcome"))
             if isinstance(n, str) and 0 < len(n) <= 120]
    if estimate is None or not names:
        return None
    event = "(?:" + "|".join(names) + ")"
    subject = (rf"(?:平均|预测|估计的)*{event}(?:的)?概率"
               rf"|(?:the )?(?:average )?(?:predicted )?(?:probability of {event}|{event} probability)")
    wording = re.compile(rf"(?:^|[，,。.!?;；：:\n])\s*(?:{subject})\s*"
                         r"(?:(?P<down>下降|降低|减少|fell|decreased|declined|dropped)"
                         r"|提高|上升|增加|rose|increased)(?:了| by)?\s*(?:约|大约|approximately|about)?\s*$", re.I)
    return wording, estimate * 100


def check(reply: str, messages: Sequence[Mapping[str, Any]]) -> tuple[Finding, ...]:
    """The decimal numbers in ``reply`` that no given number supports."""

    from .completion_iv_claims import first_stage_conflict
    iv = first_stage_conflict(reply or "", messages)
    iv_findings = (Finding(iv[0], (iv[1],)),) if iv else ()
    tokens = list(_REPLY_NUMBER.finditer(reply or ""))
    if not tokens:
        return iv_findings
    from .numeric_grounding_contrasts import contrast_checks
    contrast_numbers, contrast_findings = contrast_checks(reply, messages)
    evidence = evidence_from_messages(messages)
    probability = _probability_claim(reply, messages)
    findings: list[Finding] = []
    seen: set[str] = set()
    for match in tokens:
        text = match.group("number")
        value = _reply_value(match)
        if value is None:
            continue
        if probability and text[0].isdigit() and _POINT_UNIT.match(reply[match.end():match.end() + 24]):
            wording, estimate_pp = probability
            phrase = wording.search(reply, max(0, match.start() - 220), match.start())
            if phrase:
                signed = -value if phrase["down"] else value
                if not _rounds_to(estimate_pp, Decimal(1).scaleb(value.as_tuple().exponent), signed):
                    expected = f"{estimate_pp:+.{max(0, -value.as_tuple().exponent)}f} pp"
                    findings.append(Finding(phrase[0].lstrip("，,。. !?;；：:\n") + text, (expected,)))
                continue
        if text in seen or match.start() in contrast_numbers:
            continue
        scientific = bool(match.group("superscript") or match.group("exponent") or "e" in match.group("mantissa").lower())
        integer = not scientific and "." not in text
        count = integer and bool(
            _COUNT_BEFORE.search(reply[max(0, match.start() - 64):match.start()])
            or _COUNT_AFTER.match(reply[match.end():match.end() + 32])
        )
        if integer and not count and (abs(value) < _MIN_CHECKED_INTEGER or int(value) in _YEARS):
            continue
        supported = value >= 0 and evidence.supports_integer(value) if count else evidence.supports(value)
        if _is_threshold(reply, match.start(), match.end(), value) or supported:
            continue
        opposite = not count and evidence.supports(-value)
        if opposite and text[0] not in "+−–-" and (
                _MAGNITUDE_AFTER.match(reply[match.end():match.end() + 40])
                or _MAGNITUDE_BEFORE.search(reply[max(0, match.start() - 40):match.start()])):
            continue
        seen.add(text)
        findings.append(Finding(text, evidence.closest(-value if opposite else value),
                                unsourced=evidence.unsourced_operands(value)))
    return tuple(findings) + iv_findings + contrast_findings + group_comparison_findings(reply, messages)


# --- group comparisons -------------------------------------------------------
#
# Estimates of separate groups side by side are not a test of their difference.
# When a by-group result is in the conversation and the reply compares two of
# its groups (names both and uses comparative language), it must cite the
# group-difference test: one of its statistics or p-values, as written.

_COMPARATIVE = re.compile(
    r"(不同(?!组|的组|分组)|差异|不一样|一样|相同|更大|更小|更高|更低|高于|低于|大于|小于|强于|弱于|更强|更弱"
    r"|\bdiffer(?:s|ent|ence)?\b(?!\s+groups)|\bsame\b|\blarger\b|\bsmaller\b|\bhigher\b|\blower\b"
    r"|\bgreater\b|\bstronger\b|\bweaker\b|\bbigger\b)",
    re.IGNORECASE,
)


def _walk(value: Any):
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _group_evidence(messages: Sequence[Mapping[str, Any]]) -> tuple[set[str], list[float], bool]:
    """Group names of by-group results, and the group-difference tests' values."""
    groups: set[str] = set()
    values: list[float] = []
    by_group_seen = False
    for message in messages:
        if message.get("role") != "tool":
            continue
        text = _content_text(message.get("content"))
        if "comparing_groups" not in text:
            continue
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            continue
        for node in _walk(payload):
            if "comparing_groups" in node:
                by_group_seen = True
            for key in ("group", "key"):
                if isinstance(node.get(key), str) and ("comparing_groups" in node or "group_column" in node
                                                       or "group_index" in node):
                    groups.add(node[key])
            if isinstance(node.get("group"), str) and "group_column" in node:
                groups.add(node["group"])
            if "comparing_groups" in node and isinstance(node.get("groups"), list):
                groups.update(item["key"] for item in node["groups"]
                              if isinstance(item, Mapping) and isinstance(item.get("key"), str))
            tests = node.get("difference_tests")
            if isinstance(tests, Mapping):
                for test in tests.get("tests") or ():
                    if isinstance(test, Mapping):
                        values.extend(float(test[k]) for k in ("statistic", "p_value")
                                      if isinstance(test.get(k), (int, float)))
    return {group for group in groups if group}, values, by_group_seen


def group_comparison_findings(reply: str, messages: Sequence[Mapping[str, Any]]) -> tuple[Finding, ...]:
    groups, values, by_group_seen = _group_evidence(messages)
    if not by_group_seen or not reply:
        return ()
    named = sorted(group for group in groups if group in reply)
    if len(named) < 2 or not _COMPARATIVE.search(reply):
        return ()
    evidence = Evidence(_decimal(repr(value)) for value in values if math.isfinite(value))
    for match in _REPLY_NUMBER.finditer(reply):
        number = _reply_value(match)
        if number is not None and len(evidence) and evidence.supports(number):
            return ()
    if any(value < 0.001 for value in values) and re.search(r"[<＜]\s*0?\.001", reply):
        return ()
    cited, more = head(values, 6)
    shown = tuple(_plain(Decimal(repr(value)).quantize(Decimal("0.0001"))) if abs(value) >= 0.0001
                  else f"{value:.2e}" for value in cited)
    return (Finding(", ".join(named), shown, kind="group_comparison", closest_omitted=more),)


def _negative(finding: Finding) -> bool:
    """Every closest value is negative, so the reply lost a minus sign rather than a digit."""

    return bool(finding.closest) and all(value.lstrip().startswith(("-", "\u2212", "\u2013"))
                                         for value in finding.closest)


def _finding_line(finding: Finding, language: str) -> str:
    typed = ", ".join(finding.unsourced)
    if language == "zh":
        source = (f"；它来自一次 calculate，但其中的 {typed} 不在任何结果里：从结果里取这个数，"
                  "临界值用 calculate 的 t_critical / z_critical 算，然后重算") if typed else ""
    else:
        source = (f"; it comes from a calculate whose operand {typed} is in no result: take that number from a "
                  "result, or compute a critical value with calculate's t_critical / z_critical, then calculate again"
                  ) if typed else ""
    if not finding.closest:
        if not source:
            return finding.text
        return f"{finding.text}（{source[1:]}）" if language == "zh" else f"{finding.text} ({source[2:]})"
    closest = ", ".join(finding.closest)
    if language == "zh":
        sign = "；这个结果是负数，要带负号写" if _negative(finding) else ""
        return f"{finding.text}（最接近的结果值：{closest}{sign}{source}）"
    sign = "; the result is negative, so write it with its minus sign" if _negative(finding) else ""
    return f"{finding.text} (closest result values: {closest}{sign}{source})"


def _group_comparison_correction(finding: Finding) -> str:
    if finding.closest:
        more = f" and {finding.closest_omitted} more" if finding.closest_omitted else ""
        cite = f"Its statistics and p-values are: {', '.join(finding.closest)}{more}."
    else:
        cite = "No group-difference test was run, so say the groups were estimated separately and not compared by a test."
    return (
        f"Your last answer compared groups ({finding.text}) without citing the group-difference test. "
        "Estimates of separate groups side by side are not a test of their difference. Cite the test "
        f"(its statistic and p-value) for every claim that groups differ or are alike. {cite}"
    )


def correction_message(findings: Sequence[Finding]) -> str:
    """What the model is told when its draft fails the check."""

    comparisons = [finding for finding in findings if finding.kind == "group_comparison"]
    findings = [finding for finding in findings if finding.kind != "group_comparison"]
    if not findings:
        return (
            "[Workbench numeric check -- an automatic message, not from the user] "
            + " ".join(_group_comparison_correction(finding) for finding in comparisons)
            + " That answer has been withdrawn. Answer the user's question again, in full and in the "
            "user's language. Do not mention this check."
        )
    lines = "\n".join(f"- {_finding_line(finding, 'en')}" for finding in findings)
    return (
        "[Workbench numeric check -- an automatic message, not from the user] These numbers in your "
        "last answer do not match any result you were given, at the digits you wrote them:\n"
        f"{lines}\n"
        "That answer has been withdrawn. Answer the user's question again, in full and in the user's "
        "language, changing only the numbers listed above and keeping every sentence that carries none. "
        "Round numbers for reading (about four significant digits), always from the full "
        "value in the results: 0.098491 is 0.098 or 0.0985, never 0.099; do not paste full precision. "
        "A number you copied from a result is rounded and never recalculated: write it with its own "
        "digits and sign. For a number derived from results -- a difference, ratio, percentage, sum or "
        "odds ratio -- call the calculate tool and quote its value. Leave out any number you cannot "
        "source. Do not mention this check."
        + "".join(" " + _group_comparison_correction(finding) for finding in comparisons)
    )


def image_in_this_turn(messages: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the person's latest message came with an image.

    A number read from a picture has no result to match, so a rewrite cannot
    fix it; the reply keeps a warning that says what to compare it with.
    """

    index = len(messages) - 1
    while index >= 0 and not (messages[index].get("role") == "user" and not messages[index].get("name")):
        index -= 1
    index -= 1
    while index >= 0 and messages[index].get("name") == "workbench_attachment":
        if messages[index].get("attachment_image"):
            return True
        index -= 1
    return False


def unverified_note(findings: Sequence[Finding], language: str, *, image: bool = False) -> str:
    """The warning shown with a reply whose rewrite still failed the check."""

    comparisons = [finding for finding in findings if finding.kind == "group_comparison"]
    findings = [finding for finding in findings if finding.kind != "group_comparison"]
    notes = []
    for finding in comparisons:
        notes.append(
            f"⚠️ Workbench 核对：本条回复比较了 {finding.text} 这几组，但没有引用组间差异检验；"
            "各组分别估计的结果并排放着，不等于检验了它们的差异。"
            if language == "zh" else
            f"⚠️ Workbench check: this reply compares groups ({finding.text}) without citing the "
            "group-difference test; separate estimates side by side are not a test of a difference."
        )
    if not findings:
        return " ".join(notes)
    items = "; ".join(_finding_line(finding, language) for finding in findings)
    prefix = (" ".join(notes) + " ") if notes else ""
    if image:
        # The closest computed value says nothing about what a picture shows.
        items = "; ".join(finding.text for finding in findings)
        if language == "zh":
            return f"{prefix}⚠️ Workbench 数字核对：以下数字不是计算结果，从图片读取的数字无法自动核对，请对照图片确认：{items}。"
        return f"{prefix}⚠️ Workbench numeric check: these numbers are not computed results, and a number read from an image cannot be checked. Compare them with the image: {items}."
    if language == "zh":
        return f"{prefix}⚠️ Workbench 数字核对：以下数字与任何计算结果都对不上，请勿引用：{items}。"
    return f"{prefix}⚠️ Workbench numeric check: these numbers do not match any computed result; do not rely on them: {items}."


def unchecked_note(language: str) -> str:
    if language == "zh":
        return "⚠️ Workbench 未能自动核对本条回复中的数字，请对照结果查看。"
    return "⚠️ Workbench could not check the numbers in this reply; compare them with the results."


# --- calculate -------------------------------------------------------------

_FUNCTIONS = {
    "exp": math.exp,
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "sqrt": math.sqrt,
    "abs": abs,
}
_CONFIDENCE_LEVELS = frozenset(Decimal(level) for level in ("0.8", "0.9", "0.95", "0.98", "0.99", "0.995", "0.999"))
_CRITICAL_ARITY = {"t_critical": 2, "z_critical": 1}


def _critical_value(name: str, confidence: float, df: float | None) -> float:
    """Two-sided critical value: the (1 + confidence) / 2 quantile of t(df) or the standard normal."""
    from scipy import stats

    upper = (1.0 + confidence) / 2.0
    return float(stats.norm.ppf(upper) if name == "z_critical" else stats.t.ppf(upper, df))


_BINARY = {
    ast.Add: lambda left, right: left + right,
    ast.Sub: lambda left, right: left - right,
    ast.Mult: lambda left, right: left * right,
    ast.Div: lambda left, right: left / right,
    ast.Pow: lambda left, right: left ** right,
}
MAX_EXPRESSION_CHARS = 400


class CalculationError(ValueError):
    pass


def evaluate(expression: str) -> tuple[float, tuple[str, ...]]:
    """Evaluate arithmetic on literal numbers; return the value and operands.

    Only numbers, + - * / **, parentheses, exp/log/ln/log10/sqrt/abs and the
    two-sided critical values t_critical(confidence, df) / z_critical(confidence)
    are accepted. The operands are returned as written so the numeric check can
    confirm each one came from a result; a conventional confidence level is a
    choice the tool validates, not a result value, so it is not an operand.
    """

    if len(expression) > MAX_EXPRESSION_CHARS:
        raise CalculationError(f"expression longer than {MAX_EXPRESSION_CHARS} characters")
    try:
        tree = ast.parse(expression.replace("^", "**"), mode="eval")
    except SyntaxError as exc:
        raise CalculationError(f"not an arithmetic expression: {exc.msg}") from exc
    operands: list[str] = []

    def walk(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            operands.append(ast.get_source_segment(source, node) or repr(node.value))
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = walk(node.operand)
            if isinstance(node.operand, ast.Constant):
                literal = ast.get_source_segment(source, node)
                if literal and _decimal(literal) is not None:
                    operands[-1] = literal
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            left, right = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise CalculationError("exponent larger than 100")
            try:
                return float(_BINARY[type(node.op)](left, right))
            except ZeroDivisionError as exc:
                raise CalculationError("division by zero") from exc
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _CRITICAL_ARITY
            and len(node.args) == _CRITICAL_ARITY[node.func.id]
            and not node.keywords
        ):
            level = node.args[0]
            written = ast.get_source_segment(source, level) if isinstance(level, ast.Constant) else None
            if written is None or _decimal(written) not in _CONFIDENCE_LEVELS:
                raise CalculationError(
                    f"{node.func.id} takes a two-sided confidence level written as one of "
                    + ", ".join(sorted(str(level) for level in _CONFIDENCE_LEVELS)))
            df = walk(node.args[1]) if len(node.args) == 2 else None
            if df is not None and (df != int(df) or df < 1):
                raise CalculationError(f"{node.func.id} needs whole degrees of freedom of at least 1")
            return _critical_value(node.func.id, float(written), df)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS
            and len(node.args) == 1
            and not node.keywords
        ):
            try:
                return float(_FUNCTIONS[node.func.id](walk(node.args[0])))
            except (ValueError, OverflowError) as exc:
                raise CalculationError(f"{node.func.id} is undefined here") from exc
        raise CalculationError(
            "only numbers, + - * / ^, parentheses, exp, log, ln, log10, sqrt, abs, "
            "t_critical(confidence, df) and z_critical(confidence) are allowed"
        )

    source = expression.replace("^", "**")
    value = walk(tree)
    if not math.isfinite(value):
        raise CalculationError("the result is not a finite number")
    return value, tuple(operands)


def calculate(calculations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    results = []
    for item in calculations:
        label = str(item.get("label") or "")
        expression = str(item.get("expression") or "")
        try:
            value, operands = evaluate(expression)
        except CalculationError as exc:
            results.append({"label": label, "expression": expression, "error": str(exc)})
            continue
        results.append({
            "label": label,
            "expression": expression,
            # A double holds 15 reliable significant digits; the rest of its
            # repr is binary noise (33.76 - 32.295 prints 1.4649999999999963),
            # which would make a correct reading such as 1.47 look unsupported.
            "value": repr(float(f"{value:.15g}")),
            "operands": list(operands),
        })
    return {
        "results": results,
        "note": "Quote these values; round only from the full value shown.",
    }
