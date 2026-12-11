"""A choice of which variable causes the other that disagrees with the test's most supported causal relation.

Asked which cause-and-effect relationship between two variables is more likely, the answer is the
causal relation test.causal_direction supports most: one variable causes the other when a directed
path runs from it to the other, directly or through other variables, and neither causes the other
when no path runs either way. A relation the resamples do not determine at the confidence level is
still the more likely one; an undetermined direction is no evidence that no causal relationship
exists, and the absence of a direct edge is not the absence of a causal relation. When the final
option claims another relation than the most supported one and some option claims that one, the
draft is withdrawn once with the shares. Panels qr55-ask-4684a355 and acdd6305: from identical
results, five causal choices flipped between the estimate and "no causal relationship" run to run.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .option_check import chosen_letter, options
from .result_payloads import mappings, payloads

MESSAGE_NAME = "causal_choice_check"
MAX_REPAIRS = 1
NEITHER = "neither causes the other"

_SEPARATORS = re.compile(r"(?:[\s_]|-(?!>))+")
_BOTH = re.compile(r"double[- ]?sided|both\s+ways|bidirectional|two[- ]way|mutual|reciprocal|feedback|each\s+other|"
                   r"双向|相互|互为因果")
_REVERSED = re.compile(r"\b(?:caused|affected|influenced|driven|determined)\s+by\b|\bresults?\s+from\b|"
                       r"\bdepends?\s+on\b|受.*影响|由")
_FORWARD = re.compile(r"caus|affect|influenc|driv|lead|determin|->|→|导致|影响|引起|决定")
_NONE = re.compile(r"\bno\s+(?:causal|relation|association|effect)|\bnot\s+causally|\bindependent\b|\bneither\b|"
                   r"\bunrelated\b|无因果|没有因果|不存在因果|互不")


def _normal(text: str) -> str:
    return _SEPARATORS.sub("_", text.casefold())


def _place(name: str, text: str) -> re.Match[str] | None:
    return re.search(r"(?<![^\W_])" + re.escape(name) + r"(?![^\W_])", text)


def claim(option: str, pair: tuple[str, str]) -> str | None:
    """The causal relation an option claims for the pair, in the result's own words, else None."""
    text = _normal(option)
    first, second = (_place(_normal(name), text) for name in pair)
    if first and second:
        if _BOTH.search(text.replace("_", " ")):
            return "both"
        (earlier, early_name), (later, late_name) = sorted(((first, pair[0]), (second, pair[1])),
                                                           key=lambda placed: placed[0].start())
        between = text[earlier.end():later.start()].replace("_", " ")
        if _REVERSED.search(between):
            return f"{late_name} causes {early_name}"
        if _FORWARD.search(between):
            return f"{early_name} causes {late_name}"
        return None
    if not first and not second and _NONE.search(text.replace("_", " ")):
        return NEITHER
    return None


def _relations(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every causal_direction result given to the model, in order, with its pair and causal relation."""
    found: list[dict[str, Any]] = []
    for payload in payloads(messages):
        for item in mappings(payload):
            effect = item.get("effect")
            variables = item.get("variables")
            if (item.get("test_type") == "causal_direction" and isinstance(effect, Mapping)
                    and isinstance(effect.get("causal_relation"), str)
                    and isinstance(variables, list) and len(variables) == 2
                    and all(isinstance(name, str) for name in variables)):
                found.append({"variables": list(variables), "most_supported": effect["causal_relation"],
                              "determined": effect.get("causal_relation_determined"),
                              "estimate": effect.get("causal_relation_estimate"),
                              "bootstrap_share": effect.get("causal_relation_share"),
                              "confidence_level": effect.get("confidence_level")})
    return found


def finding(question: str, reply: str, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The chosen option, its claim and the most supported causal relation when they disagree, else None.

    The latest result whose pair the options name in a direction decides; a result whose names no option
    carries (another pair, or a name cut short in a bounded view) is passed over.
    """
    choices = options(question)
    letter = chosen_letter(reply)
    if not choices or letter not in choices:
        return None
    for relation in reversed(_relations(messages)):
        pair = (relation["variables"][0], relation["variables"][1])
        claims = {key: claim(text, pair) for key, text in choices.items()}
        if not any(value not in (None, NEITHER) for value in claims.values()):
            continue
        supported = relation["most_supported"]
        matching = [key for key, value in claims.items() if value == supported]
        if claims[letter] is None or claims[letter] == supported or not matching:
            return None
        shares = relation["bootstrap_share"] if isinstance(relation["bootstrap_share"], Mapping) else {}
        return {"letter": letter, "option": choices[letter], "claim": claims[letter], "variables": list(pair),
                "most_supported": supported, "supported_options": matching,
                "determined": bool(relation["determined"]), "confidence_level": relation["confidence_level"],
                "bootstrap_share": dict(shares), "estimate": relation["estimate"]}
    return None


def correction_message(evidence: Mapping[str, Any]) -> str:
    shares = "; ".join(f"{outcome} {share:.0%}" if isinstance(share, (int, float)) else f"{outcome} {share}"
                       for outcome, share in evidence["bootstrap_share"].items()) or "not shown"
    level = evidence.get("confidence_level")
    level_text = f"{level:.0%}" if isinstance(level, (int, float)) else "the confidence"
    supported = evidence["most_supported"]
    options_text = ", ".join(evidence["supported_options"])
    two_way = (" This acyclic graph cannot show a two-way relation, so no result here supports one."
               if evidence["claim"] == "both" else "")
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. Its final choice is "
            f"{evidence['letter']} (\"{evidence['option']}\"), but the latest test.causal_direction result for "
            f"{' and '.join(evidence['variables'])} gives the causal relation (a directed path, direct or through "
            f"other variables) in these shares of resamples: {shares}. The most supported is {supported} "
            f"(option {options_text}), " + ("determined" if evidence["determined"] else "not determined")
            + f" at the {level_text} level. A relation not determined at the level is still the more likely one; it "
            "is no evidence that neither causes the other, and no direct edge is not no causal relation." + two_way
            + " Answer with the option for the most supported causal relation, give its share and whether it is "
            "determined, or name the evidence in this conversation that outweighs it.")
