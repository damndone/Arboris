"""Narrow consistency checks for explicit claims about one selected probability contrast."""

import sys
import re


def _entity_pattern(name):
    # Use the variable itself or an ordinary inflection of its leading word.
    # Technical suffixes such as "_flag" are often omitted in prose.
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", name):
        return None
    stem = name.partition("_")[0]
    alternatives = [re.escape(name)]
    if len(stem) >= 4:
        alternatives.append(re.escape(stem) + r"(?:al|s|ing|ed)?")
    return r"\b(?:" + "|".join(alternatives) + r")\b"


def probability_claim_violations(text, facts):
    """Check positive assertions only when selected facts identify the comparison."""
    contrasts = {}
    for fact in facts:
        field = str(fact.get("field") or "")
        match = re.fullmatch(r"post_estimation:([^:]+):([^:]+)", field)
        if match:
            values = contrasts.setdefault(match[1], {})
            # Two artifacts can reuse a workflow step name.
            if match[2] in values:
                return []
            values[match[2]] = fact.get("value")
    selected = [values for values in contrasts.values() if "estimate" in values]
    if len(selected) != 1:
        return []
    contrast = selected[0]
    if (contrast.get("operation"), contrast.get("scale"), contrast.get("at")) != (
        "discrete_change", "response_probability", "observed_average",
    ):
        return []
    estimate, delta = contrast["estimate"], contrast.get("delta")
    if (type(estimate) not in (float, int) or not -1 <= estimate <= 1
            or type(delta) not in (float, int) or not 0 < abs(delta) <= sys.float_info.max):
        return []
    predictor = _entity_pattern(contrast.get("variable"))
    outcome = _entity_pattern(contrast.get("outcome"))
    if not predictor or not outcome:
        return []

    # Anchor the subject and active verb at a sentence boundary. Embedded,
    # negated, interrogative, and other actors' assertions are out of scope.
    shift = "increase" if delta > 0 else "decrease"
    subject = rf"(?:the |an? )?{predictor}\s+{shift}\s+"
    lower = r"(?:reduces|lowers|decreases)"
    higher = r"(?:raises|increases)"
    direction = rf"(?P<verb>{lower}|{higher})\s+(?:the )?(?:predicted )?{outcome}\s+probability\b"
    guarantee = rf"guarantees?\s+(?:that\s+)?(?:every|all)\s+future\s+[\w -]{{1,80}}?\s+will\s+(?:not\s+)?{outcome}"
    failures = {}
    for sentence in re.split(r"(?<=[.!?。！？])\s+|\n+", text):
        sentence = sentence.strip()
        if sentence.endswith(("?", "？")):
            continue
        comparison = re.match(subject, sentence, re.IGNORECASE)
        if comparison is None:
            continue
        predicate = sentence[comparison.end():]
        change = re.match(direction, predicate, re.IGNORECASE)
        if change:
            tail = predicate[change.end():]
            if not re.match(r"^\s*(?:[.!]|$|,?\s*and\s+guarantees?\b)", tail, re.IGNORECASE):
                continue
            reports_lower = bool(re.fullmatch(lower, change["verb"], re.IGNORECASE))
            if estimate == 0 or reports_lower != (estimate < 0):
                failures["contrast_direction_mismatch"] = (
                    "The reported probability direction contradicts the selected finite change. "
                    "Use its signed estimate for the stated predictor shift."
                )
            predicate = re.sub(r"^\s*,?\s*and\s+", "", tail, flags=re.IGNORECASE)
        if re.match(guarantee, predicate, re.IGNORECASE):
            failures["contrast_extrapolation"] = (
                "A model-based average probability change cannot guarantee outcomes for every future observation."
            )
    return list(failures.items())
