"""Ground simple asserted two-group mean contrasts in the active tool receipts."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from .numeric_grounding import Finding, _REPLY_NUMBER, _decimal, _reply_value, _rounds_to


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
_SENTENCE = re.compile(r"(?:[^。！？!?;；.\n]|\.(?=\d))+[。！？!?;；.]?")
_CONDITIONAL = re.compile(r"(?:\bif\b|\bunless\b|如果|假设|假如|若|是否|能否)", re.I)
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
    for sentence in _SENTENCE.finditer(reply):
        if sentence[0].endswith(("?", "？")) or _CONDITIONAL.search(sentence[0]):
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
        yield clause, match, c, _supported(match, c)


def _supported(match, contrast):
    expected = contrast.difference if match["left"] == contrast.second else -contrast.difference
    direction = match.groupdict().get("direction")
    value = _decimal(match["number"])
    if value is None:
        return False
    if direction and direction.lower() in {"低", "少", "lower", "less"}:
        expected = -expected
    return (direction is None or value >= 0 and expected > 0) and _rounds_to(
        expected, Decimal(1).scaleb(value.as_tuple().exponent), value)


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


def _mentions_label(text, label, *, plural=False):
    name = re.escape(label)
    if label.isascii() and label[-1].isalpha() and plural:
        name += "s?"
    return re.search(r"(?<![a-z0-9_])" + name + r"(?![a-z0-9_])", text, re.I) is not None


def _duplicate(clause, row):
    groups, outcome, center = row.get("groups"), row.get("outcome"), row.get("center")
    if not isinstance(groups, list) or len(groups) != 2 or center not in {"mean", "median"}:
        return False
    if not all(isinstance(v, str) and v and _mentions_label(clause, v) for v in groups):
        return False
    if not isinstance(outcome, str) or not outcome or not _mentions_label(clause, outcome, plural=True):
        return False
    other_center = r"中位数|\bmedian\b" if center == "mean" else r"均值|平均|\bmean\b|\baverage\w*\b"
    if re.search(other_center, clause, re.I):
        return False
    difference = _decimal(str(row.get("difference")))
    if difference is None:
        return False
    matching_amount = any(value is not None and _rounds_to(abs(difference),
                          Decimal(1).scaleb(value.as_tuple().exponent), abs(value))
                          for value in (_reply_value(m) for m in _REPLY_NUMBER.finditer(clause)))
    if not matching_amount:
        return False
    contrast = Contrast(outcome, row.get("group"), *groups, difference, "")
    match = _claim(clause, contrast, None)
    return not (match and _supported(match, contrast))


def remove_unverified_restatements(content, rows):
    """Publish covered quantities from the typed answer. Leave other claims and questions intact."""
    if not rows:
        return content
    pieces, previous = [], 0
    for sentence in _SENTENCE.finditer(content):
        text = sentence[0]
        if text.endswith(("?", "？")) or _CONDITIONAL.search(text):
            continue
        clauses = list(re.finditer(r"[^，,]+(?:[，,]|$)", text))
        keep = [part for part in clauses if not any(_duplicate(part[0].strip(" ,，.。!！;；"), row)
                                                  for row in rows if isinstance(row, dict))]
        if len(keep) == len(clauses):
            continue
        remainder = "".join(part[0] for part in keep).strip(" ,，")
        if remainder and text[-1] in ".。!！;；" and not remainder.endswith(text[-1]):
            remainder += text[-1]
        pieces.extend((content[previous:sentence.start()], remainder))
        previous = sentence.end()
    return (''.join(pieces) + content[previous:]).strip() if pieces else content
