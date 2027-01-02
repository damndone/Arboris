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
  (``unverified_note``). Deterministic revisions are rechecked and journaled.

Explicit sample sizes, observation counts and participant counts are checked
as exact integers from count fields or explicit user counts. Other whole
numbers below 1,000 and years are not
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
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from ..services.manual_report_text import (
    NUMBER_LITERAL as _REPLY_NUMBER,
    is_count_label,
    per_parameter as _per_parameter,
    report_sample_size_labels as report_sample_size_labels,
    report_sample_size_literal as report_sample_size_literal,
    has_report_sample_size_literal as has_report_sample_size_literal,
)
from .bounds import head
from .result_payloads import numeric_sources, payloads

CHECK_MESSAGE_NAME = "numeric_check"
# Written by agent/compaction.py for a summary whose numbers were not all supported.
UNVERIFIED_SUMMARY_NAME = "context_compaction_unverified"
CALCULATE_TOOL_ID = "calculate"

_MINUS = str.maketrans("−–‑", "---")
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺−", "0123456789-+-")
# Other whole numbers are checked from here up: smaller ones are too often
# prose ("3 tests", "the 5% level", "1 = male"). Years are prose too.
_MIN_CHECKED_INTEGER = 1000
_YEARS = range(1900, 2101)
# Significance levels and coverage people state without citing a result;
# exempt only where the wording shows they are thresholds ("p < 0.05",
# "the 0.05 level", "α = 0.05").
_CONVENTIONAL = frozenset(Decimal(value) for value in ("0.001", "0.01", "0.05", "0.1", "0.10", "0.9", "0.90", "0.95", "0.99"))
_THRESHOLD_BEFORE = re.compile(
    r"(?:[<>≤≥＜＞]|α|alpha|显著性水平|低于|高于|小于|大于|超过|不到|不足|below|above|under|over|exceeds?|than)\s*=?\s*$",
    re.IGNORECASE,
)
_THRESHOLD_AFTER = re.compile(r"\s*(?:的)?\s*(?:水平|显著性水平|level\b|significance\s+(?:level|threshold)\b)", re.IGNORECASE)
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


_SUBTRACTED = re.compile(r"[\w)²³*]\s*[−–-]\s+\**$")
_FACTOR = re.compile(r"\**\s*(?:[×·*]|\\times)\s*[^\W\d]")

_DECREASE_NOUN = re.compile(
    r"\b(?:reduction|decrease|decline|drop|fall)\b\*{0,2}"
    r"(?:\s+in(?:\s+(?!(?:increase|rise|gain|growth|or|and|but|of|by)\b)[^\W\d_][\w-]{0,30}){1,6})?"
    r"\s+(?:of|by)\s+(?:(?:approximately|about|roughly)\s+)?\*{0,2}$",
    re.IGNORECASE,
)


def _restates_decrease(reply, match, magnitude):
    """A reported signed estimate followed by its unsigned magnitude in prose."""
    before = reply[max(0, match.start() - 240):match.start()]
    noun = _DECREASE_NOUN.search(before)
    if not noun:
        return False
    context = str(before)[:noun.start()].rsplit("\n", 1)[-1]
    if re.search(r"\b(?:not|without|no|denies|neither)\b", context[-28:], re.I):
        return False
    previous = [n for n in _REPLY_NUMBER.finditer(context) if "." in n["number"] or n["number"][0] in "+-−–‑"]
    return bool(previous and _reply_value(previous[-1]) == -magnitude)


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
    status: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        record = {"text": self.text, "closest": list(self.closest), "kind": self.kind}
        if self.status:
            record.update(status=self.status, reason=self.reason)
        if self.closest_omitted:
            record["closest_omitted"] = self.closest_omitted
        if self.unsourced:
            record["unsourced_operands"] = list(self.unsourced)
        return record


class Evidence:
    """The numbers a reply may use, sorted for window lookups."""

    def __init__(self, values: Iterable[Decimal], unsourced: Sequence[tuple[Decimal, tuple[str, ...]]] = (), *,
                 counts: Iterable[Decimal] = (), per_parameter: Iterable[Decimal] = (), fractions=(),
                 calculated=(), share_differences=()) -> None:
        self._per_parameter = frozenset(per_parameter)
        self.calculated = frozenset(calculated)
        self.share_differences = frozenset(share_differences)
        self.fractions = frozenset(fractions)
        self._counts = frozenset(counts)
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

    def without(self, values) -> Evidence:
        """The same numbers less those named."""
        return Evidence(value for value in self._values if value not in values)

    def supports(self, value: Decimal, *, percentage=False) -> bool:
        quantum = Decimal(1).scaleb(value.as_tuple().exponent)
        if value == value.to_integral_value() and value.as_tuple().exponent >= 0 and value != 0:
            # 34,000 is written to the thousand: trailing zeros set the precision.
            digits = str(int(value))
            quantum = Decimal(1).scaleb(len(digits) - len(digits.rstrip("0")))
        for candidate in self._window(value, quantum, percentage):
            if _rounds_to(candidate, quantum, value):
                return True
            if percentage and _rounds_to(candidate * 100, quantum, value):
                return True
        return False

    def supports_integer(self, value: Decimal) -> bool:
        """Verify exact integer values for ordinary table cells, without rounding or scaling."""
        index = bisect.bisect_left(self._values, value)
        return value == value.to_integral_value() and index < len(self._values) and self._values[index] == value

    def supports_count(self, value: Decimal) -> bool:
        """An observation count must be supported by an exact count, never an arbitrary code."""
        return value == value.to_integral_value() and value in self._counts

    def supports_per_parameter(self, value: Decimal) -> bool:
        """A written ratio must be a reported ratio, rounded to the digits written."""
        quantum = Decimal(1).scaleb(value.as_tuple().exponent)
        return any(_rounds_to(reported, quantum, value) for reported in self._per_parameter)

    def closest_count(self, value: Decimal, limit: int = 2) -> tuple[str, ...]:
        """The nearest recorded counts: an equal number that is no count would contradict the finding."""
        return tuple(_plain(count) for count in heapq.nsmallest(limit, sorted(self._counts), key=lambda count: abs(count - value)))

    def closest(self, value: Decimal, limit: int = 2) -> tuple[str, ...]:
        if not self._values:
            return ()
        target = float(value)
        index = bisect.bisect_left(self._floats, target)
        nearby = self._values[max(index - limit, 0): index + limit]
        ranked = heapq.nsmallest(limit, nearby, key=lambda candidate: abs(float(candidate) - target))
        return tuple(_plain(candidate) for candidate in ranked)

    def _window(self, value: Decimal, quantum: Decimal, percentage: bool) -> list[Decimal]:
        found: list[Decimal] = []
        for scale in ((1, 100) if percentage else (1,)):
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
        value = Decimal(re.sub(r"[,\u00a0\u2009\u202f]", "", text).translate(_MINUS))
    except (InvalidOperation, ArithmeticError):
        return None
    if not value.is_finite() or not -400 < value.adjusted() < 400:
        return None
    return value


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


_SAMPLE_FIELDS = frozenset(("n", "obs", "nobs", "n_obs", "sample_size", "observations", "observation_count",
                            "row_count", "rows", "n_rows", "filtered_row_count", "complete_n", "validation_n",
                            "n_observations", "n_participants", "n_subjects", "n_complete", "used_rows"))


_USER_POPULATION = re.compile(r"^\s+(?:people|patients?|adults?|respondents?|individuals?|participants?|cases)\b", re.I)
_USER_SAMPLE = re.compile(
    r"\bsample size of (?:[^\W\d_][\w-]*\s+){1,6}(?:is|was|will be|equals)\s+$", re.I)


def _reported_counts(packet):
    for node in _walk(packet):
        for key in _SAMPLE_FIELDS.intersection(node):
            number = node[key]
            if (type(number) is int or type(number) is float and math.isfinite(number)) and number >= 0:
                yield Decimal(str(number))


_CONTEXT_ROWS = re.compile(r"(?<![\w.,-])(\d+)\s+rows(?![\w-])", re.I)


def _context_counts(text):
    """How many observations the selected result and the project's datasets hold, as the Workbench showed them."""
    from .numeric_grounding_terms import context_packet

    packet = context_packet(text)
    yield from _reported_counts(packet)
    for node in _walk(packet):
        for value in node.values():
            if isinstance(value, str):
                yield from (Decimal(count) for count in _CONTEXT_ROWS.findall(value))


def evidence_from_messages(messages: Sequence[Mapping[str, Any]]) -> Evidence:
    return _source_evidence(numeric_sources(messages))


_FAILURE_COUNT = re.compile(r"(?<![\w.,-])(?P<count>\d+)\s+(?:observations?|rows?)(?:\(s\))?(?![\w-])", re.I)
_REQUIRED_BEFORE = re.compile(
    r"(?:\b(?:at\s+(?:least|most)|(?:fewer|less|more)\s+than|minimum(?:\s+of)?|maximum(?:\s+of)?|up\s+to|needs?|requires?|use|to|or|and)"
    r"|[<>≤≥=])\s*$", re.I)
_QUOTED = re.compile(r"""["“”`].*?(?:["“”`]|$)""", re.S)


def _failure_counts(messages):
    """How many observations the Workbench itself said a failed operation stopped on.

    A failed operation certifies no result, so its message is no source of numbers. Its recorded reason still names
    the observations involved, and a reply explaining the failure repeats that. A required minimum is not such a
    count, and text the reason quotes may be the Agent's own.
    """
    from .operation_outcome import recorded_failure

    for message in messages:
        reason = _QUOTED.sub(" ", recorded_failure(message) or "")
        for match in _FAILURE_COUNT.finditer(reason):
            if not _REQUIRED_BEFORE.search(reason, 0, match.start()):
                yield Decimal(match["count"])


def _source_evidence(sources):
    """Every number the model was given, except its own words.

    The Agent's replies are not evidence (a wrong number must not certify
    itself on the next turn), nor is a numeric-check correction, which quotes
    the wrong numbers it rejects. A ``calculate`` value counts only when every
    decimal operand it used is itself supported.
    """

    values: list[Decimal] = []
    calculations: list[tuple[int, Mapping[str, Any]]] = []
    counts, fractions, calculated, per_parameter, share_differences = set(), set(), set(), set(), set()
    user_values = set()
    turn = 0
    for message, packet in sources:
        # An unverified conversation summary kept numbers that the messages it
        # replaced did not support; it must not certify them later.
        if message.get("role") == "assistant" or message.get("name") in {CHECK_MESSAGE_NAME, UNVERIFIED_SUMMARY_NAME}:
            continue
        text = _content_text(message.get("content"))
        if message.get("role") == "tool" and message.get("name") == CALCULATE_TOOL_ID:
            calculations.extend((turn, record) for record in _calculation_records(text))
            continue
        user = message.get("role") == "user" and not message.get("name")
        if user:
            turn += 1
            user_values.clear()
        if packet is not None:
            counts.update(_reported_counts(packet))
            per_parameter.update(Decimal(str(node["rows_per_parameter"])) for node in _walk(packet)
                                 if type(node.get("rows_per_parameter")) in (float,int) and math.isfinite(node["rows_per_parameter"]))
        elif message.get("role") == "system" and message.get("name") == "workbench_context":
            counts.update(_context_counts(text))
        states_ratio = re.search("parameter|coefficient|参数|系数",text,re.I)
        for match in _REPLY_NUMBER.finditer(text):
            value = _reply_value(match)
            if value is None:
                continue
            values.append(value)
            if user:
                user_values.add(value)
            elif not states_ratio:
                continue
            before, after = text[max(0, match.start() - 96):match.start()], text[match.end():match.end() + 48]
            if states_ratio and _per_parameter(before, after):
                per_parameter.add(value)
            elif user:
                if is_count_label(before, after) or _USER_SAMPLE.search(before) or _USER_POPULATION.match(after):
                    counts.add(value)
    evidence = Evidence(values)
    unsourced: list[tuple[Decimal, tuple[str, ...]]] = []
    for source_turn, record in calculations:
        expression = record.get("expression")
        value = _decimal(str(record.get("value")))
        if not isinstance(expression, str) or value is None or record.get("error"):
            continue
        ratios, steps = set(), []
        try:
            computed, written = evaluate(expression, _fractions=ratios, _trace=steps)
        except (CalculationError, ArithmeticError, TypeError, ValueError, RecursionError):
            continue
        if value not in (Decimal(str(computed)), Decimal(f"{computed:.15g}")):
            continue
        operands = [_decimal(str(operand)) for operand in written]
        if all(operand is not None and (operand == operand.to_integral_value() or evidence.supports(operand)) for operand in operands):
            if source_turn == turn:
                fractions.update(pair for pair in ratios if set(pair) <= user_values)
            calculated.add(value)
            if steps[-1][0] == "Sub" and all(abs(operand) <= 1 for operand in operands):
                share_differences.add(value)
            values.append(value)
            evidence = Evidence(values)
        else:
            missing = tuple(str(text) for text, operand in zip(written, operands)
                            if operand is not None and operand != operand.to_integral_value()
                            and not evidence.supports(operand))
            if missing:
                unsourced.append((value, missing))
    return Evidence(values, unsourced, counts=counts, per_parameter=per_parameter, fractions=fractions,
                    calculated=calculated, share_differences=share_differences)


def _calculation_records(text: str) -> list[Mapping[str, Any]]:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return []
    output = payload.get("output") if isinstance(payload, Mapping) else None
    results = output.get("results") if isinstance(output, Mapping) else None
    return [item for item in results if isinstance(item, Mapping)] if isinstance(results, list) else []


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
    return bool(_THRESHOLD_BEFORE.search(text[max(start - 12, 0):start]) or _THRESHOLD_AFTER.match(text, end, end + 48))


_POINT_UNIT = re.compile(r"^\s*(?:个百分点|percentage[ -]points?\b)", re.I)


_ANY_PUBLISHED = object()


def published_artifacts(message, operation_id, artifact_type, *, require_digest=False, with_ref=False):
    """Use the same artifact identity for a confirmed workflow and its automatic execution receipt."""
    route = message.get("role"), message.get("name")
    if route not in {("system", "workbench_operation_result"), ("tool", "run_operation")}:
        return
    for packet in payloads([message]):
        record = None
        steps = packet
        if route[0] == "tool":
            output = packet.get("output") if isinstance(packet, dict) and packet.get("ok") is True else None
            if not isinstance(output, dict) or output.get("executed") is not True:
                continue
            operation = output.get("operation")
            if not isinstance(operation, dict) or operation.get("status") != "completed":
                continue
            record, steps = operation.get("record_id"), output.get("results")
            if not isinstance(record, str) or not record:
                continue
        if not isinstance(steps, list):
            continue
        for step in steps:
            if (not isinstance(step, dict) or not step.get("operation_id")
                    or (operation_id is not _ANY_PUBLISHED and step["operation_id"] != operation_id)
                    or step.get("status") != "completed" or not isinstance(step.get("artifacts"), list)):
                continue
            for artifact in step["artifacts"]:
                if (not isinstance(artifact, dict) or not artifact.get("artifact_type")
                        or (artifact_type is not _ANY_PUBLISHED and artifact["artifact_type"] != artifact_type)):
                    continue
                ref, key = artifact.get("evidence_ref"), artifact.get("artifact_id")
                if not isinstance(ref, dict) or not isinstance(key, str) or not key or key != ref.get("artifact_id"):
                    continue
                if require_digest and not ref.get("sha256"):
                    continue
                owner = ref.get("operation_record_id")
                if (not isinstance(owner, str) or not owner or (record is not None and record != owner)
                        or step.get("operation_record_id", owner) != owner):
                    continue
                yield (ref if with_ref else (owner, key)), artifact.get("result")


def warning_sources(messages, language):
    """Label only visible warning receipts from this turn, without interpreting generated prose."""
    from ..services.operation_presentation import workflow_receipt_owner
    from ..repository.operation_records import result_conflict

    visible = {}
    observed = False
    for message, packet in numeric_sources(messages):
        route = message.get("role"), message.get("name")
        if route[0] == "user":
            observed = False
            visible.clear()
            continue
        if route == ("tool", "run_operation") and isinstance(packet, Mapping):
            output = packet.get("output")
            if not isinstance(output, Mapping) or output.get("executed") is not True:
                continue
            operation = output.get("operation")
            if (not isinstance(operation, Mapping) or operation.get("status") != "completed"
                    or not workflow_receipt_owner(output)):
                continue
            observed = True
        elif route == ("system", "workbench_operation_result"):
            if getattr(message.get("content"), "status", "") == "completed":
                observed = True
        else:
            continue
        for ref, result in published_artifacts(
                message, _ANY_PUBLISHED, _ANY_PUBLISHED, require_digest=True, with_ref=True):
            if not isinstance(result, Mapping) or result_conflict(result):
                continue
            observed = True
            key = ref["operation_record_id"], ref["artifact_id"]
            warnings = result.get("warnings")
            entry = (ref["sha256"], warnings)
            if visible.setdefault(key, entry) != entry:
                visible[key] = None
    if not observed:
        return ""
    items = []
    for (owner, artifact), entry in visible.items():
        if not entry or not isinstance(entry[1], list) or not re.fullmatch("[a-f0-9]{64}", str(entry[0])):
            continue
        for issue in entry[1]:
            if isinstance(issue, Mapping):
                issue = issue.get("code") or issue.get("message")
            if isinstance(issue, str) and issue.strip() and len(items) < 4:
                label = " ".join(f"{owner}/{artifact} · {issue}".replace("`", " ").split())
                if len(label) <= 220:
                    items.append("`" + label + "`")
    if language == "zh":
        return ("Arboris 本轮回执中的警告为 " + "、".join(items) + "。其他警告未核实。"
                if items else "本轮可见回执未提供可引用的警告，回答中提及的产品警告均未核实。")
    return ("Arboris warnings recorded this turn · " + " · ".join(items) + ". Other warnings are unverified."
            if items else "No warning is cited in the visible receipts. Any product warning mentioned is unverified.")


def _probability_claim(reply, messages):
    """Directional wording applies only to the one recorded effect of this question."""
    if not re.search(r"个百分点|percentage[ -]points?", reply, re.I):
        return None
    effects = {}
    for message in reversed(messages):
        if message.get("role") == "user" and not message.get("name"):
            break
        for identity, result in published_artifacts(message, "postestimation.discrete_change", "post_estimation"):
            if identity in effects and effects[identity] != result:
                return None
            effects[identity] = result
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
    subject = (rf"(?:平均|预测|估计的)*(?P<complement>未|不)?{event}(?:的)?概率"
               rf"|(?:the )?(?:average )?(?:predicted )?(?:probability of {event}|{event} probability)")
    wording = re.compile(rf"(?:^|[，,。.!?;；：:\n])\s*(?:{subject})\s*"
                         r"(?:(?P<down>下降|降低|减少|fell|decreased|declined|dropped)"
                         r"|提高|上升|增加|rose|increased)(?:了| by)?\s*(?:约|大约|approximately|about)?\s*$", re.I)
    se = _decimal(str(result.get("std_error")))
    return wording, estimate * 100, se * 100 if se is not None and se >= 0 else None


def _profiled_counts(sources):
    """The missing and valid counts behind each missing share a dataset profile records."""
    from ..services.statistic_evidence import profile_counts

    for _, packet in sources:
        for node in _walk(packet):
            columns = node.get("columns")
            for column in columns if isinstance(columns, list) else ():
                if isinstance(column, Mapping):
                    yield from map(Decimal, profile_counts(node.get("row_count"), column.get("missing_rate")) or ())


def _sourced_whole_numbers(tokens, evidence, sources):
    """The whole numbers of a reply that some result holds, or that two of those give as a sum or difference."""
    from .numeric_grounding_prose import derived_whole_numbers

    stated = sorted({value for match in tokens if "." not in match["number"]
                     and (value := _reply_value(match)) is not None and value > 0})
    profiled = set(_profiled_counts(sources)) if stated else set()
    return derived_whole_numbers(stated, (value for value in stated if value in profiled or evidence.supports_integer(value)))


def _reversed_reason(first: str, second: str, direction: str, words: str) -> str:
    if re.search(r"[\u4e00-\u9fff]", words):
        return f"从 {first} 到 {second} 是{'下降' if direction == 'fall' else '上升'}"
    return f"{first} to {second} is a {'decrease' if direction == 'fall' else 'increase'}"


def check(reply: str, messages: Sequence[Mapping[str, Any]], *, _audit=None, _sources=None) -> tuple[Finding, ...]:
    """The decimal numbers in ``reply`` that no given number supports."""

    from .completion_iv_claims import first_stage_conflict
    sources = list(numeric_sources(messages)) if _sources is None else _sources
    failure_counts = frozenset(_failure_counts(messages))
    messages = [message for message, _ in sources]
    iv = first_stage_conflict(reply or "", messages)
    iv_findings = (Finding(iv[0], (iv[1],)),) if iv else ()
    tokens = list(_REPLY_NUMBER.finditer(reply or ""))
    from .numeric_grounding_contrasts import contrast_checks, derived_positions
    from .numeric_grounding_prose import (restates_in_percent, reversed_changes, sentence_term_findings, states_a_decrease, unsourced_whole_number,
                                          uses_critical_value, written_arithmetic)
    from .numeric_grounding_derived import FitChanges
    contrast_numbers, contrast_findings = contrast_checks(reply, messages) if tokens else (set(), ())
    derived = changes = None
    from .numeric_grounding_claims import C, V, U, review
    from .numeric_grounding_comparisons import holds_as_comparison
    from .numeric_grounding_inference import run_name_parts, writes_a_run_name
    packets = list(payloads(messages)) if tokens else []
    audit = _audit or review(reply or "", messages, disable="repair", sources=sources)
    resolved = {c.start for c in audit.claims if c.status == V}
    from .numeric_grounding_rows import row_check
    evidence = _source_evidence(sources)
    rows = row_check(reply or "", messages, evidence)
    issues = [Finding(c.observed, (c.expected,) if c.expected is not None else (), status=c.status, reason=c.reason)
              for c in audit.claims
              if c.status != V and not (c.ambiguous and rows.of(c.start, c.field))]
    issues.extend(Finding(f"{field} {role}", status=U, reason="Requested statistic missing")
                  for field, role in audit.missing)
    if not tokens:
        return tuple(issues) + iv_findings
    issues.extend(Finding(words, status=C, reason=_reversed_reason(first, second, direction, words))
                  for _, words, first, second, direction in reversed_changes(reply))
    probability = _probability_claim(reply, messages)
    effect_end = None
    findings: list[Finding] = []
    seen: set[str] = set()
    unsupported: dict[str, tuple[int, int, Decimal]] = {}
    whole = _sourced_whole_numbers(tokens, evidence, sources)
    decimals = [abs(value) for match in tokens if "." in match["number"] and (value := _reply_value(match)) is not None]
    reproduced = Evidence(written_arithmetic(reply, evidence, whole))

    def in_percent(end):
        return bool(re.match(r"[ *]*(?:[%％]|percent(?:age)?\b)", reply[end:end + 24], re.I))

    def lowers(start, end):
        return (_MAGNITUDE_AFTER.match(reply[end:end + 40]) or states_a_decrease(reply, start, end)
                or _MAGNITUDE_BEFORE.search(reply[max(0, start - 40):start]))

    for match in tokens:
        text = match.group("number")
        value = _reply_value(match)
        if value is None:
            continue
        if not probability and _POINT_UNIT.match(reply[match.end():match.end()+24]) and re.search(
                r"概率|probability",reply[max(0,match.start()-100):match.start()],re.I) and re.search(
                r"下降|上升|增加|提高|decreased|increased",reply[max(0,match.start()-60):match.start()],re.I):
            issues.append(Finding(text,status=U,reason="Need one current probability effect for this event"))
            continue
        if probability and text[0].isdigit() and _POINT_UNIT.match(reply[match.end():match.end() + 24]):
            wording, estimate_pp, _ = probability
            phrase = wording.search(reply, max(0, match.start() - 220), match.start())
            if phrase:
                signed = -value if phrase["down"] else value
                effect_end = match.end()
                if phrase["complement"]:
                    estimate_pp = -estimate_pp
                if not _rounds_to(estimate_pp, Decimal(1).scaleb(value.as_tuple().exponent), signed):
                    expected = f"{estimate_pp:+.{max(0, -value.as_tuple().exponent)}f} pp"
                    findings.append(Finding(phrase[0].lstrip("，,。. !?;；：:\n") + text, (expected,)))
                continue
        if effect_end and probability[2] is not None and re.fullmatch(
                r"\s*(?:个百分点|percentage[ -]points?)\s*[(（,，]\s*(?:标准误|SE\b|standard error)(?:为| is)?\s*[=:：]?\s*",
                reply[effect_end:match.start()], re.I):
            scaled = probability[2]
            unit = _POINT_UNIT.match(reply[match.end():match.end()+24])
            quantum = Decimal(1).scaleb(value.as_tuple().exponent)
            if not _rounds_to(scaled,quantum,value) and (unit or not _rounds_to(scaled/100,quantum,value)):
                findings.append(Finding(text,(f"{scaled} pp",)))
            continue
        before, after = reply[max(0, match.start()-64):match.start()], reply[match.end():match.end()+64]
        if _per_parameter(before.rstrip(" *_`"), after.lstrip(" *_`")):
            if value < 0 or not evidence.supports_per_parameter(value):
                findings.append(Finding(text,evidence.closest_count(value),status=U,
                                        reason="Use a reported observations per parameter ratio, not a sample count"))
            continue
        if text in seen or match.start() in contrast_numbers or match.start() in resolved:
            continue
        scientific = bool(match.group("superscript") or match.group("exponent") or "e" in match.group("mantissa").lower())
        integer = not scientific and "." not in text
        count = is_count_label(before, after)
        beside = rows.estimates.get(match.start())
        percentage = in_percent(match.end()) or bool(beside and in_percent(beside.start + len(beside.text)))
        if reproduced.supports(value, percentage=percentage) or uses_critical_value(reply, match.start(), match.end(), value):
            continue
        if integer and not count and (abs(value) < _MIN_CHECKED_INTEGER or int(value) in _YEARS) and not unsourced_whole_number(
                reply, match.start(), match.end(), value, whole, decimals, evidence, percentage=percentage):
            continue
        supported = (value >= 0 and evidence.supports_count(value) if count
                     else evidence.supports(value, percentage=percentage))
        if _is_threshold(reply, match.start(), match.end(), value) or supported:
            continue
        if count and value in failure_counts and not is_count_label(
                reply[max(0, match.start() - 64):match.start()], ""):
            continue
        if not count and not percentage and writes_a_run_name(reply, match.start(), match.end(), run_name_parts(sources)):
            continue
        if derived is None:
            derived = derived_positions(reply, messages, tokens, evidence.fractions)
        if match.start() in derived:
            continue
        if changes is None:
            changes = FitChanges(reply, sources)
        if changes.says(reply, match):
            continue
        if not count and holds_as_comparison(reply, match.start(), value, packets, percentage=percentage):
            continue
        opposite = not count and evidence.supports(-value, percentage=percentage)
        if opposite and text[0] not in "+−–‑-":
            if (_SUBTRACTED.search(reply, 0, match.start()) and _FACTOR.match(reply, match.end())
                    or _restates_decrease(reply, match, value) or lowers(match.start(), match.end())
                    or beside and beside.text[0].isdigit() and lowers(beside.start, beside.start + len(beside.text))):
                continue
        seen.add(text)
        unsupported[text] = match.start(), match.end(), value
        findings.append(Finding(text, evidence.closest_count(value) if count else evidence.closest(-value if opposite else value),
                                unsourced=evidence.unsourced_operands(value)))
    verified = [(match.start(), match.end(), value) for match in tokens if "." in match["number"]
                and match["number"] not in {finding.text for finding in findings} and not in_percent(match.end())
                and (value := _reply_value(match)) is not None] if unsupported else []
    findings = [finding for finding in findings if finding.text not in unsupported
                or not restates_in_percent(reply, *unsupported[finding.text], verified, evidence.share_differences)]
    from .numeric_grounding_terms import term_row_findings
    flagged = {finding.text for finding in findings}
    bound = tuple(finding for finding in (*term_row_findings(reply, messages, evidence.calculated, resolved=resolved, rows_of=rows),
                                          *sentence_term_findings(reply, messages, evidence))
                  if finding.text.split(": ", 1)[1] not in flagged)
    bound += tuple(finding for finding in rows.findings if finding.text not in flagged
                   and all(finding.text != other.text.split(": ", 1)[1] for other in bound))
    labels = {item.text for item in bound}
    titles = {(c.observed,c.reason):title for c in audit.claims
              if (title:=f"{c.field}: {c.observed}") in labels}
    flagged = {issue.text for issue in issues}
    issues = [replace(i,text=titles[(i.text,i.reason)]) if (i.text,i.reason) in titles else i for i in issues]
    bound = tuple(i for i in bound if i.text not in titles.values())
    return (tuple(issues) + tuple(item for item in findings if item.text not in flagged) + bound
            + iv_findings + contrast_findings + group_comparison_findings(reply, messages))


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
    if finding.status:
        return f"{finding.text} ({finding.reason})"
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

    scoped = [finding for finding in findings if finding.status]
    findings = [finding for finding in findings if not finding.status]
    comparisons = [finding for finding in findings if finding.kind == "group_comparison"]
    findings = [finding for finding in findings if finding.kind != "group_comparison"]
    notes = []
    for finding in scoped:
        label = ("Conflicting statistic" if finding.status == "CONTRADICTED" else "Evidence needed")
        if language == "zh":
            label = "统计量冲突" if finding.status == "CONTRADICTED" else "需补充证据"
        notes.append(f"⚠️ Workbench · {label} · {_finding_line(finding,language)}")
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


def evaluate(expression: str, *, _fractions=None, _trace=None) -> tuple[float, tuple[str, ...]]:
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
    except RecursionError as exc:
        raise CalculationError("expression too deeply nested") from exc
    except SyntaxError as exc:
        raise CalculationError(f"not an arithmetic expression: {exc.msg}") from exc
    operands: list[str] = []

    def walk(node: ast.AST) -> float:
        value = compute(node)
        if _trace is not None and not isinstance(node, ast.Expression):
            children = [ids[c] for c in ast.iter_child_nodes(node) if c in ids]
            operator = (node.func.id if isinstance(node, ast.Call) else
                        type(node.op).__name__ if hasattr(node, "op") else "literal")
            ids[node] = len(_trace)
            _trace.append((operator, children, value))
        return value

    ids = {}

    def compute(node: ast.AST) -> float:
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
            if (_fractions is not None and isinstance(node.op, ast.Div)
                    and all(isinstance(n, ast.Constant) and type(n.value) is int for n in (node.left, node.right))
                    and 0 < node.left.value < node.right.value <= 2**53):
                _fractions.add((node.left.value, node.right.value))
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
    try:
        value = walk(tree)
    except (TypeError, OverflowError, RecursionError) as exc:
        raise CalculationError("expression outside the finite arithmetic budget") from exc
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
