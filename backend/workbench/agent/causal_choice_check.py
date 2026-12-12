"""A choice of which variable causes the other that disagrees with the test's most supported direct edge.

Asked which cause-and-effect relationship between two measured variables is more likely, the answer
is the edge of the causal graph over the measured variables that test.causal_direction supports
most: x -> y answers "x causes y", and no direct edge answers "no causal relationship", a
dependence that runs through the other variables or a shared cause (user decision 2026-12-11).
An outcome the resamples do not determine at the confidence level is still the more likely one;
an undetermined direction is not by itself no causal relationship. When the final option claims
another outcome than the most supported one and some option claims that one, the draft is
withdrawn once with the shares. Panels qr55-ask-4684a355 and acdd6305: from identical results,
five causal choices flipped between the estimate and "no causal relationship" run to run.

A direct edge is relative to the columns in the graph. When the result behind the choice leaves out
continuous columns of the data and the graph has room, the draft is first withdrawn with those columns,
to run the graph over them or say why each cannot be a common cause (panel qr55-ask-e6e8a150: 239
graphed 6 of 12 columns, 283 only the pair).
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .option_check import chosen_letter, options
from .result_payloads import mappings, payloads

MESSAGE_NAME = "causal_choice_check"
MAX_REPAIRS = 2
NEITHER = "neither causes the other"

_SEPARATORS = re.compile(r"(?:[^\w→]|_)+")
_BOTH = re.compile(r"double[- ]?sided|both\s+ways|bidirectional|two[- ]way|mutual|reciprocal|feedback|each\s+other|"
                   r"双向|相互|互为因果")
_REVERSED = re.compile(r"\b(?:caused|affected|influenced|driven|determined)\s+by\b|\bresults?\s+from\b|"
                       r"\bdepends?\s+on\b|受.*影响|由")
_FORWARD = re.compile(r"caus|affect|influenc|driv|lead|determin|->|→|导致|影响|引起|决定")
_NEGATIVE = re.compile(r"\b(?:not|never|no|cannot|[a-z]+n t)\b|不|并非|没有|未曾")
_NONE = re.compile(r"\bno\s+(?:causal|direct (?:causal|edge))|\bnot\s+causally|\bneither causes\b|"
                   r"无因果|没有因果|不存在因果|互不为因果")


def _normal(text: str) -> str:
    """Case and punctuation aside: p44/42, P44-42 and p44_42 are one name; an arrow stays an arrow."""
    return _SEPARATORS.sub("_", text.casefold().replace("->", "→"))


def _place(name: str, text: str) -> re.Match[str] | None:
    return re.search(r"(?<![^\W_])" + re.escape(name) + r"(?![^\W_])", text)


def claim(option: str, pair: tuple[str, str]) -> str | None:
    """The causal relation an option claims for the pair, in the result's own words, else None."""
    text = _normal(option)
    first, second = (_place(_normal(name), text) for name in pair)
    if first and second:
        (earlier, early_name), (later, late_name) = sorted(((first, pair[0]), (second, pair[1])),
                                                           key=lambda placed: placed[0].start())
        between = text[earlier.end():later.start()].replace("_", " ")
        predicate = first.re.sub(" ", second.re.sub(" ", text)).replace("_", " ")
        negations = _NEGATIVE.findall(between)
        if len(negations) > 1 or len(negations) != len(_NEGATIVE.findall(predicate)):
            return None
        if _BOTH.search(predicate):
            return None if negations else "both"
        if _REVERSED.search(between):
            direction = f"{late_name} causes {early_name}"
        elif _FORWARD.search(between):
            direction = f"{early_name} causes {late_name}"
        else:
            return None
        return f"not: {direction}" if negations else direction
    if not first and not second and _NONE.search(text.replace("_", " ")):
        return NEITHER
    return None


def _as_claim(edge: str) -> str:
    cause, arrow, effect = edge.partition(" -> ")
    return f"{cause} causes {effect}" if arrow else NEITHER


def _relations(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every causal_direction result given to the model, in order, with its pair and most supported edge."""
    found: list[dict[str, Any]] = []
    for payload in payloads([m for m in messages if m.get("role") in ("tool", "system")]):
        for item in mappings(payload):
            effect = item.get("effect")
            variables = item.get("variables")
            if (item.get("test_type") == "causal_direction" and isinstance(effect, Mapping)
                    and isinstance(effect.get("most_supported_edge"), str)
                    and isinstance(variables, list) and len(variables) == 2
                    and all(isinstance(name, str) and name for name in variables) and variables[0] != variables[1]
                    and effect["most_supported_edge"] in
                    {"no direct edge", f"{variables[0]} -> {variables[1]}", f"{variables[1]} -> {variables[0]}"}):
                found.append({"variables": list(variables), "most_supported": effect["most_supported_edge"],
                              "determined": effect.get("most_supported_edge_determined"),
                              "bootstrap_share": effect.get("bootstrap_share"),
                              "causal_relation": effect.get("causal_relation"),
                              "confidence_level": effect.get("confidence_level"),
                              "left_out_columns": effect.get("left_out_columns"),
                              "left_out_count": effect.get("left_out_count"),
                              "graph_room": effect.get("graph_room")})
    return found


def finding(question: str, reply: str, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The chosen option, its claim and the most supported direct edge when they disagree, else None.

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
        if claims[letter] is None:
            return None
        left_out = relation["left_out_columns"] if isinstance(relation["left_out_columns"], list) else []
        if (left_out and isinstance(relation["graph_room"], int) and relation["graph_room"] > 0
                and not _graph_already_questioned(messages)):
            return {"kind": "incomplete_graph", "letter": letter, "variables": list(pair),
                    "left_out_columns": [str(column) for column in left_out],
                    "left_out_count": relation["left_out_count"], "graph_room": relation["graph_room"]}
        supported = _as_claim(relation["most_supported"])
        if claims[letter].startswith("not: ") and claims[letter] != f"not: {supported}":
            return None
        matching = [key for key, value in claims.items() if value == supported]
        if claims[letter] == supported or not matching:
            return None
        shares = relation["bootstrap_share"] if isinstance(relation["bootstrap_share"], Mapping) else {}
        return {"letter": letter, "option": choices[letter], "claim": claims[letter], "variables": list(pair),
                "most_supported": relation["most_supported"], "supported_options": matching,
                "determined": bool(relation["determined"]), "confidence_level": relation["confidence_level"],
                "bootstrap_share": dict(shares), "causal_relation": relation["causal_relation"]}
    return None


_INCOMPLETE_GRAPH_MARK = "continuous column(s) of the data"


def _graph_already_questioned(messages: Sequence[Mapping[str, Any]]) -> bool:
    return any(message.get("name") == MESSAGE_NAME and _INCOMPLETE_GRAPH_MARK in str(message.get("content") or "")
               for message in messages)


def _incomplete_graph_message(evidence: Mapping[str, Any]) -> str:
    left_out = evidence["left_out_columns"]
    count = evidence.get("left_out_count") or len(left_out)
    listed = ", ".join(left_out) + (f" and {count - len(left_out)} more" if count > len(left_out) else "")
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. Its final choice "
            f"{evidence['letter']} rests on a test.causal_direction graph for {' and '.join(evidence['variables'])} "
            f"that leaves out {count} {_INCOMPLETE_GRAPH_MARK}: {listed}. A direct edge is relative to the "
            "columns in the graph, and a measured common cause left out can put an edge where the graph over every "
            f"measured variable has none. The graph can take {evidence['graph_room']} more. Run test.causal_direction "
            "again with them in column_bindings.columns and the pair in options.focus, or say for each one left out why it cannot be "
            "a common cause (an identifier, a value recorded after both), then answer from that result.")


def correction_message(evidence: Mapping[str, Any]) -> str:
    if evidence.get("kind") == "incomplete_graph":
        return _incomplete_graph_message(evidence)
    shares = "; ".join(f"{outcome} {share:.0%}" if isinstance(share, (int, float)) else f"{outcome} {share}"
                       for outcome, share in evidence["bootstrap_share"].items()) or "not shown"
    level = evidence.get("confidence_level")
    level_text = f"{level:.0%}" if isinstance(level, (int, float)) else "the confidence"
    options_text = ", ".join(evidence["supported_options"])
    two_way = (" This acyclic graph cannot show a two-way relation, so no result here supports one."
               if evidence["claim"] == "both" else "")
    relation = evidence.get("causal_relation")
    path = (f" Through other variables, the most supported relation is {relation}; that is not a direct edge."
            if isinstance(relation, str) and _as_claim(evidence["most_supported"]) != relation else "")
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. Its final choice is "
            f"{evidence['letter']} (\"{evidence['option']}\"), but the latest test.causal_direction result for "
            f"{' and '.join(evidence['variables'])} gives the direct edge of the causal graph over the analysis "
            f"columns in these shares of resamples: {shares}. The most supported is {evidence['most_supported']} "
            f"(option {options_text}), " + ("determined" if evidence["determined"] else "not determined")
            + f" at the {level_text} level. Which of two measured variables causes the other is answered by that "
            "edge: x -> y is x causes y, and no direct edge is no causal relationship under this direct-edge convention. An outcome not "
            "determined at the level is still the more likely one, and an undetermined direction is not by itself "
            "no causal relationship." + path + two_way + " Answer with the option for the most supported direct "
            "edge, give its share and whether it is determined, or name the evidence in this conversation that "
            "outweighs it.")
