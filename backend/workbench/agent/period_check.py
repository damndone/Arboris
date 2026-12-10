"""An answer from the earlier period when the data measure it in two and the question names neither.

When the data hold one measurement in two periods (columns that differ only by before/after or
pre/post), the question's own ask names no period, and either every such column the Agent's tool
calls read is the earlier one or the reply names only the earlier period, the draft is withdrawn once and the Agent is asked which period the
question means. A treated-versus-control comparison reads the outcome after treatment; the earlier
values are its baseline. Panel qr55-ask-4684a355 and two exploratory rounds: 380 and 381 compared
the pre-treatment columns in three of four runs, with a protocol rule saying otherwise.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .bounds import head
from .result_payloads import mappings, payloads, tool_call_text

MESSAGE_NAME = "period_check"
MAX_REPAIRS = 1

_PERIODS = (("before", "after", ""), ("pre", "post", "_"))
_NAMES_PERIOD = re.compile(
    r"\b(?:before|after|pre|post|prior|baseline|follow[- ]?up|initial|final|subsequent|change[sd]?|growth|"
    r"over\s+time|pre-?treatment|post-?treatment|difference[- ]in[- ]differences?|both\s+periods)\b"
    r"|之前|之后|前后|变化|基期|处理前|处理后", re.I)
_EARLIER_IN_REPLY = re.compile(r"\b(?:before|pre-?treatment|pre-?period|baseline|prior\s+to)\b|之前|处理前", re.I)
_LATER_IN_REPLY = re.compile(r"\b(?:after|post-?treatment|post-?period|follow-?up)\b|之后|处理后", re.I)
_SENTENCE_BREAK = re.compile(r"(?<=[.?!])\s+|(?<=[？。])|\n+")


def _ask(question: str) -> str:
    """The question's ask: its sentences that end in a question mark, else its last sentence."""
    sentences = [part.strip() for part in _SENTENCE_BREAK.split(question or "") if part.strip()]
    asks = [sentence for sentence in sentences if sentence.endswith(("?", "？"))]
    return " ".join(asks) if asks else (sentences[-1] if sentences else "")


def _split(name: str) -> tuple[str, str] | None:
    lowered = name.casefold()
    for early, late, separator in _PERIODS:
        for token, side in ((early, "early"), (late, "late")):
            for stem in ((lowered[: -len(token)] if lowered.endswith(separator + token) else None),
                         (lowered[len(token):] if lowered.startswith(token + separator) else None)):
                if stem and stem.strip("_- ") and (separator or len(stem.strip("_- ")) >= 2):
                    return stem.strip("_- ") + "|" + early, side
    return None


def column_names(messages: Sequence[Mapping[str, Any]]) -> set[str]:
    names: set[str] = set()
    for payload in payloads(messages):
        for item in mappings(payload):
            columns = item.get("columns")
            if isinstance(columns, list):
                names.update(column if isinstance(column, str) else column.get("name")
                             for column in columns if isinstance(column, str)
                             or (isinstance(column, Mapping) and isinstance(column.get("name"), str)))
    names.discard(None)
    return names


def paired_columns(names: set[str]) -> dict[str, dict[str, str]]:
    pairs: dict[str, dict[str, str]] = {}
    for name in names:
        split = _split(name)
        if split:
            pairs.setdefault(split[0], {})[split[1]] = name
    return {stem: sides for stem, sides in pairs.items() if {"early", "late"} <= set(sides)}


def finding(question: str, reply: str, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The earlier-period columns read and their later counterparts, else None."""
    if not reply or _NAMES_PERIOD.search(_ask(question)):
        return None
    pairs = paired_columns(column_names(messages))
    if not pairs:
        return None
    calls = tool_call_text(messages).casefold()

    def read(name: str) -> bool:
        return re.search(r"(?<![\w])" + re.escape(name.casefold()) + r"(?![\w])", calls) is not None

    early = [sides for sides in pairs.values() if read(sides["early"])]
    only_earlier_read = bool(early) and not any(read(sides["late"]) for sides in pairs.values())
    answer = reply.split("FINAL ANSWER")[0]
    earlier_answered = bool(_EARLIER_IN_REPLY.search(answer)) and not _LATER_IN_REPLY.search(answer)
    if not (only_earlier_read or earlier_answered):
        return None
    early = early or list(pairs.values())
    shown, omitted = head(sorted((sides["early"], sides["late"]) for sides in early), 4)
    return {"earlier_read": [pair[0] for pair in shown], "later_unread": [pair[1] for pair in shown],
            **({"pairs_omitted": omitted} if omitted else {})}


def correction_message(evidence: Mapping[str, Any]) -> str:
    early = ", ".join(evidence.get("earlier_read") or ())
    late = ", ".join(evidence.get("later_unread") or ())
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. The question's ask names "
            f"no period, and this answer rests on the earlier columns ({early}) of measurements the data also hold "
            f"for the later period ({late}). Decide which period the question means: a comparison of a treated with a "
            "control group reads the outcome after treatment, and the earlier values are its baseline; a change reads "
            "both. Compute the answer for that period, name the period in the answer, and say why it is the one asked.")
