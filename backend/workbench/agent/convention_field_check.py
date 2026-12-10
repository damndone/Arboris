"""An answer taken from one convention of a quantity whose declared conventions disagree here.

A result may declare ``conventions``: for a quantity, the fields that compute it under different
conventions, beside ``definitions`` naming each. It declares them only where they give different
values (network.centrality: closeness on a network that is not connected). When the reply's answer
is one of those fields and another convention rounds differently, the draft is withdrawn once and
the Agent is shown every convention's value and definition beside the question's own words about
the quantity, so the choice is made against the question rather than by the field's plain name.
Panel qr55-ask-4684a355 and two exploratory rounds: 403 answered the reachable-only closeness three
times where the question sums over all other nodes.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from .bounds import head
from .result_payloads import mappings, payloads

MESSAGE_NAME = "convention_field_check"
MAX_REPAIRS = 1

_FINAL = re.compile(r"FINAL ANSWER:\s*(.+)", re.I)
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")
_SENTENCE_BREAK = re.compile(r"(?<=[.?!])\s+|\n+")


def _answer_numbers(reply: str) -> list[Decimal]:
    final = _FINAL.findall(reply or "")
    text = final[-1] if final else (reply or "")
    numbers = []
    for token in _NUMBER.findall(text):
        try:
            numbers.append(Decimal(token))
        except InvalidOperation:
            continue
    return numbers


def _rounds_to(value: Any, answer: Decimal) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    places = -answer.as_tuple().exponent if answer.as_tuple().exponent < 0 else 0
    return Decimal(repr(value)).quantize(Decimal(1).scaleb(-places)) == answer


def _question_words(question: str, quantity: str) -> str:
    sentences = [part.strip() for part in _SENTENCE_BREAK.split(question or "") if part.strip()]
    shown, omitted = head([sentence for sentence in sentences if quantity.casefold() in sentence.casefold()], 2)
    return str(" ".join(shown))[:400] + (f" ({omitted} more sentences name it)" if omitted else "")


def finding(question: str, reply: str, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The quantity, the convention the answer used and every other convention's value, else None."""
    answers = _answer_numbers(reply)
    if not answers:
        return None
    for payload in payloads(messages):
        for result in mappings(payload):
            conventions, definitions = result.get("conventions"), result.get("definitions")
            if not isinstance(conventions, Mapping) or not isinstance(definitions, Mapping):
                continue
            for quantity, fields in conventions.items():
                fields = [field for field in fields or () if isinstance(field, str)]
                for row in mappings(result):
                    present = [field for field in fields if field in row]
                    if len(present) < 2:
                        continue
                    for answer in answers:
                        used = [field for field in present if _rounds_to(row[field], answer)]
                        others = [field for field in present if field not in used]
                        if used and others:
                            return {
                                "quantity": str(quantity), "answer": str(answer), "used": used[0],
                                "values": {field: row[field] for field in present},
                                "definitions": {field: str(definitions.get(field, "")) for field in present},
                                "question_words": _question_words(question, str(quantity)),
                            }
    return None


def correction_message(evidence: Mapping[str, Any]) -> str:
    listed = "; ".join(f"{field} = {evidence['values'][field]} ({evidence['definitions'].get(field) or 'no definition'})"
                       for field in evidence["values"])
    words = evidence.get("question_words")
    asked = f" The question says: \"{words}\"." if words else " The question gives no definition of it."
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. Its answer "
            f"{evidence['answer']} is {evidence['used']}, one convention for {evidence['quantity']}, and here the "
            f"conventions give different values: {listed}.{asked} Answer with the convention whose definition matches "
            "the question's own words, name it, and say in one sentence why it matches.")
