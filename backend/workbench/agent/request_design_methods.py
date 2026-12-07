"""User-facing estimator names and their required design context."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .task_requirements import _QUOTED_TEXT


@dataclass(frozen=True)
class MethodRequest:
    family: str
    names: tuple[str, ...]
    design_terms: tuple[str, ...]


METHOD_REQUESTS = (
    MethodRequest("did", ("TWFE", "two-way fixed effects", "双向固定效应"),
                  ("DiD", "difference-in-differences", "differences-in-differences", "event study",
                   "event-study", "Sun-Abraham", "Callaway-Sant'Anna", "双重差分", "事件研究")),
)

_ACTION = re.compile(r"(?:^|[;；.。!！:：]\s*|\(\d+\)\s*|（\d+）\s*)"
                     r"(?:(?:please|then|also)\s+)*(?P<english>fit|estimate|run|compare|use|apply)\s+"
                     r"(?:(?:a|the|an|baseline|conventional|standard)\s+)*"
                     r"|(?:^|[;；。！:：])\s*(?:请)?(?P<chinese>拟合|估计|运行|比较|采用|使用)", re.I)


_DATA_APPLICATION = re.compile(r"\b(?:on|using|in|for) (?:this|these|our|my|the uploaded|the selected)\b"
                               r"|在(?:本|此|这)|用(?:本|此|这)|基于(?:本|此|这)", re.I)


def _term(text, term, *, leading=False):
    latin = term.isascii()
    token = (r"(?<![a-z0-9_])" if latin else "") + re.escape(term) + (r"(?![a-z0-9_])" if latin else "")
    return re.match(token, text, re.I) if leading else re.search(token, text, re.I)


def requested_design_family(question: str) -> str | None:
    """Bind only a named estimator requested as an analysis action."""
    question = _QUOTED_TEXT.sub(" ", question).strip()
    for action in _ACTION.finditer(question):
        clause = re.split(r"[;；.!?。！？\n]", question[action.end():], maxsplit=1)[0].strip()
        if (action.group("english") or action.group("chinese")).lower() in {"compare", "比较"}:
            if not _DATA_APPLICATION.search(clause):
                continue
        for declaration in METHOD_REQUESTS:
            if (any(_term(clause, name, leading=True) for name in declaration.names)
                    and any(_term(clause, term) for term in declaration.design_terms)):
                return declaration.family
    return None


_DISTRIBUTION_TERMS = re.compile(
    r"\b(?:quantiles?|percentiles?|deciles?|quartiles?|median regression|distributional"
    r"|(?:across|along|throughout|over) the (?:\w+ ){0,2}distribution|(?:upper|lower) tail|tails of)\b"
    r"|分位|中位数回归|(?:整个|不同|各个|沿)[^，。？！?!]{0,6}分布|分布的?(?:两端|不同位置|各处|上下)|两端|尾部",
    re.I)
_CONTRAST_LOW_HIGH = re.compile(
    r"\b(?:low|lower|bottom|poor)(?:er)?[- ]\w*[^.?!]{0,40}\b(?:and|vs\.?|versus|or|than|as (?:much|well) as|compared (?:to|with))\s+"
    r"(?:the\s+)?(?:high|higher|top|rich)\w*\b"
    r"|低[^，。？！?!]{0,16}(?:和|与|及|、|跟|还是|以及|对比|相比)[^，。？！?!]{0,3}高", re.I)
_EFFECT_VARIES = re.compile(r"\b(?:same|differ\w*|vary|varies|heterogene\w*|equal|similar)\b"
                            r"|一样|相同|不同|差异|异质|有别|区别", re.I)


def asks_outcome_distribution(question: str) -> bool:
    """Whether the request asks how an effect varies across the outcome's distribution."""
    question = _QUOTED_TEXT.sub(" ", question)
    return bool(_DISTRIBUTION_TERMS.search(question)
                or _CONTRAST_LOW_HIGH.search(question) and _EFFECT_VARIES.search(question))
