"""Ground simple asserted two-group mean contrasts in the active tool receipts."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from .numeric_grounding import Finding, _decimal, _rounds_to


@dataclass(frozen=True)
class Contrast:
    outcome: str
    group: str
    first: str
    second: str
    difference: Decimal
    source: str

    def equation(self):
        return f"{self.second} − {self.first} = {self.difference:.4g}"


def _rows(messages):
    for message in reversed(messages):
        if message.get("role") == "user" and not message.get("name"):
            break
        if message.get("role") != "tool" or message.get("name") != "run_operation":
            continue
        raw = message.get("content")
        if isinstance(raw, str):
            if '"difference"' not in raw:
                continue
            try:
                raw = json.loads(raw)
            except ValueError:
                continue
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            continue
        output = raw.get("output")
        for step in _records(output, "results"):
            for artifact in _records(step, "artifacts"):
                ref = artifact.get("evidence_ref")
                if (not isinstance(ref, dict) or not ref.get("sha256") or not artifact.get("artifact_id")
                        or ref.get("artifact_id") != artifact["artifact_id"]):
                    continue
                for row in _records(artifact.get("result"), "results"):
                    yield row, str(ref["sha256"])


def _records(parent, key):
    items = parent.get(key) if isinstance(parent, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else ()


def _contrasts(messages):
    contrasts = set()
    for row, source in _rows(messages):
        labels, effect = row.get("groups"), row.get("effect")
        outcome, group = row.get("outcome"), row.get("group")
        if not isinstance(labels, list) or len(labels) != 2 or not isinstance(effect, dict):
            continue
        if not all(isinstance(v, str) and 0 < len(v) <= 120 for v in (*labels, outcome, group)) or labels[0] == labels[1]:
            continue
        a, b, diff = (_decimal(str(effect.get(key))) for key in (f"mean_{labels[0]}", f"mean_{labels[1]}", "difference"))
        if None in (a, b, diff) or (b > a) - (b < a) != (diff > 0) - (diff < 0):
            continue
        contrasts.add(Contrast(outcome, group, *labels, diff, source))
    return contrasts


_CLAUSE = re.compile(r"[^，,。！？!?；;\n.]+(?:\.(?=\d)[^，,。！？!?；;\n.]*)*")
_NUMBER = r"(?P<number>[+−–-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?)"


def _claim(text, contrast, requested_label):
    a, b = map(re.escape, (contrast.first, contrast.second))
    labels = f"(?:{a}|{b})"
    left, right = f"(?P<left>{labels})", f"(?P<right>{labels})"
    metric = re.escape(contrast.outcome)
    bound_labels = "|".join(re.escape(v) for v in (contrast.outcome, requested_label) if v)
    subject = rf"{left}\s*组?\s*(?:的?\s*(?:平均|均值)(?:{bound_labels})?)?\s*"
    patterns = (
        rf"(?:{metric}\s*(?:的均值差为|mean difference[:=]?)\s*)?{left}\s*[−–-]\s*{right}\s*=\s*{_NUMBER}",
        rf"{subject}比\s*{right}\s*组?\s*(?:更)?(?P<direction>高|低|多|少)(?:出|了)?\s*{_NUMBER}",
        rf"{subject}(?P<direction>高|低|多|少)于\s*{right}\s*组?\s*{_NUMBER}",
        rf"(?:group\s+)?{left}(?:'s\s+mean\s+{metric})?\s+(?:is|was)\s+"
        rf"(?P<direction>higher|lower|greater|less)\s+than\s+(?:group\s+)?{right}\s+by\s+{_NUMBER}",
    )
    for pattern in patterns:
        match = re.fullmatch(r"\s*" + pattern + r"\s*", text, re.I)
        if match and match["left"] != match["right"] and {match["left"], match["right"]} == {contrast.first, contrast.second}:
            return match
    return None


def _claims(reply, messages):
    contrasts = _contrasts(messages)
    if not contrasts:
        return
    question = next((m.get("content") for m in reversed(messages) if m.get("role") == "user" and not m.get("name")), "")
    requested_label = None
    if len({c.outcome for c in contrasts}) == 1 and isinstance(question, str) and question.count("均值差") == 1:
        label = re.search(r"(?:两组的|两组间的|比较|检验)([\u3400-\u9fff]{1,24}?)均值差", question)
        if label:
            term = label[1].rsplit("的", 1)[-1]
            if term and not re.search(r"[、和与及]", term):
                requested_label = term
    for sentence in re.finditer(r"(?:[^。！？!?;；.\n]|\.(?=\d))+[。！？!?;；.]?", reply):
        if sentence[0].endswith(("?", "？")) or re.search(
                r"(?:\bif\b|\bunless\b|如果|假设|假如|若|是否|能否)", sentence[0], re.I):
            continue
        yield from _sentence_claims(reply, sentence, contrasts, requested_label)


def _sentence_claims(reply, sentence, contrasts, requested_label):
    for clause in _CLAUSE.finditer(reply, sentence.start(), sentence.end()):
        if not clause[0].strip():
            continue
        matched = [(c, m) for c in contrasts if (m := _claim(clause[0], c, requested_label))]
        if len(matched) != 1:
            continue
        c, match = matched[0]
        expected = c.difference if match["left"] == c.second else -c.difference
        direction = match.groupdict().get("direction")
        value = _decimal(match["number"])
        if value is None:
            continue
        if direction and direction.lower() in {"低", "少", "lower", "less"}:
            expected = -expected
        supported = (direction is None or value >= 0 and expected > 0) and _rounds_to(
            expected, Decimal(1).scaleb(value.as_tuple().exponent), value)
        yield clause, match, c, supported


def contrast_checks(reply, messages):
    checked, conflicts = set(), []
    for clause, match, contrast, supported in _claims(reply, messages):
        checked.add(clause.start() + match.start("number"))
        if not supported:
            conflicts.append(Finding(clause[0].strip(), (contrast.outcome + ": " + contrast.equation(),)))
    return checked, tuple(conflicts)


def reconcile_contrast_claims(content, messages, language):
    pieces, previous = [], 0
    for clause, _, contrast, supported in _claims(content, messages):
        if supported:
            continue
        prefix = " 的均值差为 " if language == "zh" else " mean difference: "
        pieces.extend([content[previous:clause.start()], clause[0][:len(clause[0]) - len(clause[0].lstrip())],
                       contrast.outcome + prefix + contrast.equation()])
        previous = clause.end()
    return "".join([*pieces, content[previous:]])
