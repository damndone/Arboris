"""A group's proportion answered as a ratio of the group's summaries instead of the mean of each unit's proportion.

User decision 2026-12-11: when each row is a unit carrying counts and the question asks for a group's
proportion, the proportion is the mean over the group's units of each unit's own proportion (derive the
per-row ratio, then its group mean); the pooled share, the group's counts summed before dividing, answers
only a question that asks for the share among all of them pooled. The reply names its convention. Panels
4684a355, acdd6305 and e6e8a150: 380 and 381 divided group means or sums of the count columns in five of
six runs, so the answer weighted large units more and changed from run to run.

When the question asks for a proportion without asking for the pooled share, and a division in the reply
or in this turn's calculations takes its numerator and its denominator (or every term of a sum in it)
from means or sums the results reported, the draft is withdrawn once.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .bounds import head
from .result_payloads import mappings, payloads, tool_call_text

MESSAGE_NAME = "proportion_check"
MAX_REPAIRS = 1

_ASKS = re.compile(r"\b(?:proportion|share|fraction|percentage)s?\s+of\b|比例|占比|比重|所占", re.I)
_POOLED = re.compile(r"\bpooled\b|\b(?:all|total)\s+\w+\s+(?:combined|together)\b|\bin\s+total\b|\boverall\s+share\b"
                     r"|合计|汇总|总体占比", re.I)
_NUMBER = r"(\d+(?:\.\d+)?)"
_DIVISION = re.compile(r"(?P<num>\d+(?:\.\d+)?)\s*/\s*(?:\(\s*(?P<sum>\d+(?:\.\d+)?(?:\s*\+\s*\d+(?:\.\d+)?)+)\s*\)"
                       r"|(?P<den>\d+(?:\.\d+)?))")
_SUMMARY_KEYS = frozenset({"mean", "sum", "total"})


def _summaries(messages: Sequence[Mapping[str, Any]]) -> list[float]:
    found: list[float] = []
    for payload in payloads(messages):
        for item in mappings(payload):
            for key in _SUMMARY_KEYS & set(item):
                value = item[key]
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    found.append(float(value))
    return found


def _reported(text: str, summaries: Sequence[float]) -> bool:
    value = float(text)
    places = len(text.partition(".")[2])
    return any(abs(value - summary) <= 0.5 * 10 ** -places + 1e-12 for summary in summaries if summary != 0)


def _pooled_divisions(text: str, summaries: Sequence[float]) -> list[str]:
    pooled = []
    for match in _DIVISION.finditer(text):
        numerator = match["num"]
        terms = re.findall(_NUMBER, match["sum"]) if match["sum"] else [match["den"]]
        if _reported(numerator, summaries) and all(_reported(term, summaries) for term in terms):
            pooled.append(match.group(0))
    return pooled


_STATED_SHARE = re.compile(r"(?<![\d.])0\.\d{2,}(?!\d)")


def _group_shares(messages: Sequence[Mapping[str, Any]], text: str) -> dict[float, str]:
    """Infer a pooled share only for a named numerator within a single reported group."""
    shares: dict[float, str] = {}
    for payload in payloads(messages):
        for item in mappings(payload):
            columns = item.get("variables")
            if not isinstance(columns, Mapping) or not ("value" in item or "key" in item):
                continue
            for statistic in ("sum", "mean"):
                values = {name: float(value[statistic]) for name, value in columns.items()
                          if isinstance(name, str) and isinstance(value, Mapping)
                          and type(value.get(statistic)) in (int, float)
                          and math.isfinite(value[statistic]) and value[statistic] > 0}
                for part, part_value in values.items():
                    if not re.search(r"(?<![a-z0-9_])" + re.escape(part) + r"(?![a-z0-9_])", text, re.I):
                        continue
                    for other, other_value in values.items():
                        if other != part:
                            shares.setdefault(part_value / (part_value + other_value),
                                              f"{part} {statistic} / ({part} + {other}) {statistic}")
    return shares


def _stated_pooled_shares(reply: str, shares: Mapping[float, str]) -> list[str]:
    found = []
    for match in _STATED_SHARE.finditer(reply):
        text = match.group(0)
        tolerance = 0.5 * 10 ** -len(text.partition(".")[2]) + 1e-12
        named = next((how for share, how in shares.items() if abs(float(text) - share) <= tolerance), None)
        if named:
            found.append(f"{text} = {named}")
    return found


def _since_last_user(messages: Sequence[Mapping[str, Any]], *, include_corrections: bool) -> Sequence[Mapping[str, Any]]:
    """This draft's own calculations: a correction or a new request starts a fresh draft (qrdata 380, 6f863f10)."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") == "user" and (include_corrections or not message.get("name")):
            return messages[index + 1:]
    return messages


def finding(question: str, reply: str, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The divisions of reported group summaries behind a proportion answer, else None."""
    if not reply or not _ASKS.search(question or "") or _POOLED.search(question or ""):
        return None
    messages = _since_last_user(messages, include_corrections=False)
    summaries = _summaries(messages)
    if not summaries:
        return None
    calculations = tool_call_text(_since_last_user(messages, include_corrections=True))
    divisions = (_pooled_divisions(reply + "\n" + calculations, summaries)
                 + _stated_pooled_shares(reply, _group_shares(messages, question + "\n" + reply)))
    if not divisions:
        return None
    shown, omitted = head(list(dict.fromkeys(divisions)), 3)
    return {"divisions": shown, **({"divisions_omitted": omitted} if omitted else {})}


def correction_message(evidence: Mapping[str, Any]) -> str:
    listed = "; ".join(evidence["divisions"])
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. It computes a proportion "
            f"by dividing group summaries the results reported ({listed}). That is the pooled share: the counts summed "
            "over the group's units before dividing, so large units weigh more. Where each row is a unit with its own "
            "counts, a group's proportion is the mean over its units of each unit's proportion. With data.feature_recipe, "
            "derive each row's total (derived_variable add of the count columns that make up the whole), then the "
            "row's proportion (ratio of the part's count to that total), then take its group mean. A row whose total "
            "is zero has no proportion: leave it out and say how many. Use the pooled share only if the question asks "
            "for the share among all of them pooled. Answer again, naming the convention you used.")
