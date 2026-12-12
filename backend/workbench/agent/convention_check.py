"""A percentage-change answer says which scale its effect comes from.

The v1.9.1 QR55 sentinel answered "the percentage increase per year of education" from a
level regression divided by the outcome mean (3.74%) where the log-outcome semi-elasticity
gives 4.11%. Both are conventions; choosing one silently is the defect. When the person asks
for a percentage change, the reply states a percentage, and every fit read in this
conversation models its outcome in levels, the draft is withdrawn once and the Agent is told
the two conventions and how to fit the log outcome. A reply that names its convention passes.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .method_check import _payloads
from .result_payloads import mappings
from .bounds import head

MESSAGE_NAME = "convention_check"
MAX_REPAIRS = 1

_CHANGE_WORDS = r"(?:increase|decrease|change|rise|growth|gain|drop|decline|higher|lower|more|less)"
_ASKS = re.compile(
    rf"(?<![\w.])(?:percent(?:age)?|%)\s+{_CHANGE_WORDS}\b"
    rf"|{_CHANGE_WORDS}s?\s+(?:of|by|in)\s+(?:what|how\s+many)\s+percent"
    r"|by\s+what\s+percentage"
    r"|百分之几|百分比(?:变化|增长|增加|提高|下降|减少)|(?:增长|增加|提高|下降|减少)(?:了)?百分之|(?:增长|变化|下降)率",
    re.I)
_POINTS = re.compile(r"percentage[ -]points?|个百分点", re.I)
_STATES_PERCENT = re.compile(r"\d\s*%|\d\s*percent(?!age[ -]points?)|百分之[\d一二三四五六七八九十]", re.I)
_NAMES_CONVENTION = re.compile(
    r"\blog(?:arithm)?\b|\blog\(|\bln\(|semi-?elastic|\(exp\(|expm1|对数|半弹性"
    r"|(?:divided|relative)\s+(?:by|to)\s+the\s+(?:sample\s+)?mean|at\s+the\s+mean|除以(?:样本)?均值|相对(?:于)?均值",
    re.I)
_LOG_OUTCOME = re.compile(r"^(?:np\.)?log(?:1p|10|2)?\s*\(|^ln\s*\(|^l(?:og|n)_|_l(?:og|n)$|^log[A-Z]", re.I)
_OUTCOME_KEYS = ("outcome", "y_variable", "dependent_variable", "depvar", "response")


def asks_percent_change(question: str) -> bool:
    """The person asks for a relative (percent) change, not a change in percentage points."""
    return bool(_ASKS.search(question or "")) and not _POINTS.search(question or "")


def fitted_outcomes(messages: Sequence[Mapping[str, Any]]) -> set[str]:
    return {item[key].strip() for _, payload in _payloads(messages) for item in mappings(payload)
            for key in _OUTCOME_KEYS if isinstance(item.get(key), str) and item[key].strip()
            and ("model_family" in item or "model_type" in item or "predictors" in item)}


def finding(question: str, reply: str, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The level outcomes when a percent-change answer rests on them without naming its convention."""
    if not asks_percent_change(question) or not _STATES_PERCENT.search(reply or "") or _NAMES_CONVENTION.search(reply):
        return None
    outcomes = fitted_outcomes(messages)
    if not outcomes or any(_LOG_OUTCOME.search(name) for name in outcomes):
        return None
    shown, omitted = head(sorted(outcomes), 4)
    return {"outcomes": shown, **({"outcomes_omitted": omitted} if omitted else {})}


def correction_message(evidence: Mapping[str, Any]) -> str:
    outcome = ", ".join(evidence.get("outcomes") or ()) or "the outcome"
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. The person asked for a "
            f"percentage change, and every fit read here models {outcome} in levels. A level coefficient divided by "
            "the outcome mean is one convention; the semi-elasticity of a model of log(outcome) is another, and they "
            "differ. Fit the log outcome (create the log column, then the same model with it as the outcome; report "
            "100 x b, or 100 x (exp(b) - 1) through inspect_project_coefficient_transforms expm1_percent), or keep the "
            "level model and name the convention you used and the alternative. Then answer again.")
