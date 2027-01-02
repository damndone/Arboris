"""Read explicit bilingual predicates on the visible coefficient and test records."""
from __future__ import annotations

import re
from decimal import Decimal

from ..projects import RUN_ID_SHAPE
from .numeric_grounding import _content_text, _decimal

RUN = re.compile(r"(?:\brun(?:[\s_-]*id)?\b|运行(?:编号|记录|标识)?)[\s`*#:=：]*"
                 r"(?P<id>(?:\d{8}_\d{6}_\d{6}_)?[a-f\d]{8})(?![a-z\d_])", re.I)
_NULL = r"(?:(?:the\s+)?null(?:\s+hypothesis)?\b|H[_ ]?[0₀](?!\w)|原假设|零假设)"
_DENIAL = (r"\b(?:not|cannot|can't|can\s+not|could\s+not|do(?:es)?n't|didn't|"
           r"fail(?:ed|s)?\s+to|unable\s+to|insufficient\s+evidence\s+to)\s+|"
           r"并未|未能|不能|无法|不足以|并不|不应|没有|不|未|没")
DECISION = re.compile(
    rf"(?P<passive>{_NULL}(?:\s+for\s+[`\w.-]+|[:：]\s*[`\w.-]+\s*=\s*[+−-]?[\d.]+)?\s*(?:(?:is|was|has\s+been)\s+)?)?"
    rf"(?P<no>{_DENIAL})?(?(passive)(?:被?拒绝|(?:be\s+)?rejected\b)|(?:拒绝|\breject(?:s|ed|ing)?)\s*{_NULL})", re.I)
ACCEPT = re.compile(rf"(?:\baccept(?:s|ed|ing)?\s+|接受|证实){_NULL}", re.I)
_SUBJECT = re.compile(r"\b(?:estimate|coefficient|CI|interval|null(?: hypothesis)?|H[_ ]?[0₀])\s+(?:for|on|of)\s+"
                      r"(?!the\b|this\b|a\b)[`*]*[^\W\d]|[\w`*]{1,90}\s*的(?:估计)?(?:系数|置信区间|零假设|原假设)", re.I)
_EFFECT = re.compile(r"\b(?:estimates?|coefficients?|effects?|slopes?|associations?)\b|系数|估计值|效应|斜率|影响", re.I)
DIRECTION = re.compile(
    rf"(?P<no>{_DENIAL}|\bnon[- ]?)?(?:为|是|呈)?(?:"
    r"(?P<up>\bpositive\b(?!\s+control)|(?<![校修更订矫改])正(?!常|确|态|在|好|规|则)|(?:高于|大于|超过)\s*(?:零|0(?!\d|\.\d)))|"
    r"(?P<down>\bnegative\b(?!\s+control)|负(?!责|担|荷)|(?:低于|小于)\s*(?:零|0(?!\d|\.\d))))", re.I)
_INTERVAL = re.compile(r"(?:(?P<coverage>\d{1,3}(?:\.\d+)?)\s*[%％]\s*(?:的\s*)?)?"
                       r"(?:\bCI\b|\b(?:confidence\s+)?interval\b|(?:置信)?区间)", re.I)
INTERVAL = re.compile(
    rf"(?P<no>{_DENIAL})?(?:(?P<inside>\b(?:contain|include|cover)s?\b|包含|包括|含有|覆盖|含)"
    r"|(?P<outside>\bexcludes?\b|排除)|(?P<cross>\b(?:cross(?:es)?|straddles?)\b|跨过?|穿过))"
    r"\s*(?P<value>zero\b|零|[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)", re.I)
_TEST_VALUE = re.compile(r"(?:[=<>≤≥]|\b(?:equals?|is)\s+|等于|为)\s*([+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?|zero\b|零)", re.I)
_QUESTION = re.compile(r"\b(?:whether|supposing|hypothetically)\b|是否|假设如果", re.I)


def run_targets(phrase, ids):
    for match in RUN.finditer(phrase):
        key = match["id"]
        choices = {rid for rid in ids if rid == key or rid.endswith("_" + key)}
        yield match, next(iter(choices)) if len(choices) == 1 else None


_CUT_BEFORE = re.compile(r"(?:…|\.{3})\s?$")
_CUT_AFTER = re.compile(r"\s?(?:…|\.{3})")


def run_name_parts(sources):
    """The pieces of every run id the model was given; its own words name none."""
    return frozenset(part for message, _ in sources if message.get("role") != "assistant"
                     for run in RUN_ID_SHAPE.findall(_content_text(message.get("content"))) for part in run.split("_"))


def writes_a_run_name(reply, start, end, parts):
    """Whether digits stand for a run: a whole piece of its id, shown cut off ("…766707")."""
    return reply[start:end] in parts and bool(
        _CUT_BEFORE.search(reply, max(0, start - 4), start) or _CUT_AFTER.match(reply, end))


def explicit_subject(phrase):
    return _SUBJECT.search(phrase)


def _value(word):
    return Decimal(0) if word.lower() in ("zero", "零") else _decimal(word)


def unsupported_null(statement):
    clean = re.sub(r"(?:alpha|α|显著性水平|p\s*值)\s*=?\s*[\d.]+|\bp(?:[- ]?value)?\s*[=<≥>≤]+\s*[\d.]+",
                   "", statement, flags=re.I)
    return any(_value(m[1]) != 0 or m[0][0] in "<>≤≥" for m in _TEST_VALUE.finditer(clean))


def _field(row, role):
    values = row.fields.get(role)
    if values and len(values) == 1:
        return values[0]


def predicate(match, phrase, names):
    if _QUESTION.search(phrase):
        return
    if match.re is DIRECTION:
        if not _EFFECT.search(phrase) and not (names and re.search(r"\b(?:is|are|was|were|has)\b|[呈为是]|正向|负向", phrase, re.I)):
            return

        def applies(row):
            value = _field(row, "estimate")
            if value is not None:
                return (value > 0 if match["up"] else value < 0) != bool(match["no"])

        return "direction", applies, "Check the sign against the estimate for the same term and run."
    interval = _INTERVAL.search(phrase)
    if not interval:
        return
    point = _value(match["value"])
    coverage = Decimal(interval["coverage"]) / 100 if interval["coverage"] else None

    def applies(row):
        lo, hi = _field(row, "ci_lower"), _field(row, "ci_upper")
        if point is None or lo is None or hi is None or lo > hi or (coverage is not None and row.coverage != coverage):
            return
        contains = lo < point < hi if match["cross"] else lo <= point <= hi
        claimed_inside = bool(match["outside"]) == bool(match["no"])
        return contains == claimed_inside

    return "interval", applies, "Check both bounds and the confidence level against the same term and run."
