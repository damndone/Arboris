"""The words of a manual report: a readable first draft, and its values.

A manual report's prose belongs to the person writing it, but its numbers
come from the run's evidence. The draft therefore writes every number as a
value marker, ``[[v:<fact id>]]``: the reading view and every export replace
the marker with the fact's stored value, formatted by one rule, so editing the
prose can never change a number. The evidence snapshot itself is unchanged;
this module only decides how a draft reads (user review 3: the old draft
listed every fact as "metric · aic: 674 [[c:…]]", which nobody could read).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Iterable, Mapping

from .operation_presentation import operation_title

NUMBER_LITERAL = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"(?P<number>(?P<mantissa>(?:(?<![\d%‰])(?<![\d%‰]\s)[+−–‑-])?(?:(?:\d{1,3}(?:[,\u00a0\u2009\u202f]\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+−-]?\d+)?)"
    r"(?:\s*[×xX*·]\s*10\s*(?:"
    r"(?P<superscript>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
    r"|(?:\^|\*\*)\s*\(?\s*(?P<exponent>[-+−]?\d+)\s*\)?"
    r"))?)"
    r"(?![A-Za-z0-9_]|\.\d)"
)

_COUNT_BEFORE = re.compile(
    r"(?:样本(?:量|人数)?|观测(?:数|数量)|参与者(?:人数|数量)|受试者(?:人数|数量)|人数"
    r"|\bsample\s+size|\bnumber\s+of\s+(?:observations|participants)|\bn\s*[=:])"
    r"\s*(?:为|是|有|共|is|was|were|[=:：])?\s*$",
    re.IGNORECASE,
)
_COUNT_AFTER = re.compile(
    r"^\s*(?:(?:个|名)\s*)?(?:观测(?:值)?|样本|参与者|受试者"
    r"|(?:observations?|participants?|subjects?)\b)",
    re.IGNORECASE,
)
_REPORT_COUNT_BEFORE = re.compile(
    r"\b(?:nobs|n_obs|n)\s*[=:：]\s*$|\bsample\s+(?:size|of)\s*(?:[:=：]|of)?\s*$",
    re.IGNORECASE,
)
_REPORT_COUNT_LABEL_END = r"(?:\s*\(\s*n(?:_?obs)?\s*\))?\s*(?:[=:：]|(?:is|was|were|of)\b)?\s*$"
_REPORT_ROWS_BEFORE = re.compile(r"(?:\b(?:observations?|rows)|观测(?:数|数量))" + _REPORT_COUNT_LABEL_END, re.IGNORECASE)
_REPORT_ROWS_AFTER = re.compile(r"^(?:(?:panel\s+|complete-case\s+)?observations?\b|rows?\b|(?:个\s*)?观测(?:值)?)",
                                re.IGNORECASE)
_REPORT_UNITS_BEFORE = re.compile(
    r"(?:\b(?:unit\s+count|number\s+of\s+(?:panel\s+)?units)|(?:^|[:·#])\s*units)" + _REPORT_COUNT_LABEL_END,
    re.IGNORECASE,
)
_REPORT_UNITS_AFTER = re.compile(r"^(?:panel\s+)?units?\b", re.IGNORECASE)
_REPORT_FIT_BEFORE = re.compile(r"\b(?:fit(?:ted)?|estimated)\s+(?:on|using)\s*$|\b(?:model|fit)\s+used\s*$", re.IGNORECASE)


_PARAMETER = r"(?:estimated\s+|fitted\s+)?(?:parameter|coefficient)\b"
_PER_PARAMETER_BEFORE = re.compile(
    r"每(?:一)?个?(?:估计|待估|拟合|模型)?(?:参数|系数)(?:平均|大约|约|对应|有|为|观测数|[:：=\s])*$"
    r"|(?:\bper\s+|/\s*)" + _PARAMETER + r"\s*(?:[:=：]|is|was)?\s*$", re.I)
_PER_PARAMETER_AFTER = re.compile(
    r"^\s*(?:(?:rows?|observations?|cases)\s*(?:per\s+|/\s*|for\s+each\s+)" + _PARAMETER +
    r"|(?:个\s*)?观测(?:值)?\s*(?:/|每)\s*(?:个\s*)?(?:参数|系数))", re.I)


def per_parameter(before, after):
    return bool(_PER_PARAMETER_BEFORE.search(before) or _PER_PARAMETER_AFTER.match(after))


def is_count_label(before: str, after: str) -> bool:
    return bool(_COUNT_BEFORE.search(before) or _COUNT_AFTER.match(after))


def report_sample_size_labels(text: str, start: int, end: int, *, bound: bool = False) -> set[str]:
    """Find explicit sample-size labels next to a literal or bound value."""
    before = text[max(0, start - 64):start].rstrip(" *_`\t\r\n")
    after = text[end:end + 64].lstrip(" *_`\t\r\n")
    labels: set[str] = set()
    if per_parameter(before,after):
        return labels
    if _REPORT_COUNT_BEFORE.search(before) or is_count_label(before, after):
        labels.add("sample")
    if _REPORT_ROWS_BEFORE.search(before) or _REPORT_ROWS_AFTER.match(after):
        labels.add("rows")
    if _REPORT_UNITS_BEFORE.search(before) or (_REPORT_UNITS_AFTER.match(after)
            and (bound or labels or _REPORT_FIT_BEFORE.search(before))):
        labels.add("units")
    return labels


def has_report_sample_size_literal(text: str) -> bool:
    return report_sample_size_literal(text) is not None


def report_sample_size_literal(text: str) -> str | None:
    """The line around the first written number that reads as a sample size."""
    for match in NUMBER_LITERAL.finditer(text):
        if report_sample_size_labels(text, match.start(), match.end()):
            start = text.rfind("\n", 0, match.start()) + 1
            end = text.find("\n", match.end())
            line = text[start:end if end != -1 else len(text)].strip()
            return line if len(line) <= 160 else line[:157] + "..."
    return None


VALUE_MARKER = re.compile(r"\[\[v:([A-Za-z0-9._-]+)\]\]")
CITATION_MARKER = re.compile(r"\[\[c:([^\]]+)\]\]")
MODEL_ID_FIELD = "model/id"
MODEL_SAMPLE_SIZE_FIELD = "model/nobs"
MODEL_SAMPLE_SIZE_BASIS_FIELD = "inference/nobs_basis"
_MISSING = "—"


def _is_p_value(field: str) -> bool:
    return field.rsplit("/", 1)[-1] in {"p_value", "pvalue", "p_value_corrected"}


def format_number(value: float) -> str:
    """About four significant digits; large numbers keep their integer digits.

    Mirrors frontend/src/format/numbers.ts formatEstimate so a report reads the
    same on screen and in its exports.
    """
    if not math.isfinite(value):
        return _MISSING
    if value == 0:
        return "0"
    magnitude = abs(value)
    if magnitude >= 1000:
        return f"{value:,.0f}"
    if magnitude < 1e-4:
        mantissa, exponent = f"{value:.2e}".split("e")
        return f"{float(mantissa):g}e{int(exponent)}"
    return f"{float(f'{value:.4g}'):g}"


def format_p_value(value: float) -> str:
    if not math.isfinite(value):
        return _MISSING
    return "< 0.001" if value < 0.001 else f"{value:.3f}"


def format_fact_value(fact: Mapping[str, Any]) -> str:
    # Same words as frontend/src/manual/ReportEvidence.tsx factValue.
    value = fact.get("value")
    if value is None:
        return "Not reported"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, int):
        return f"{value:,}" if abs(value) >= 1000 else str(value)
    if isinstance(value, float):
        return format_p_value(value) if _is_p_value(str(fact.get("field", ""))) else format_number(value)
    return str(value)


#: Markers name a fact by a prefix of its id: "f_" and ten hex digits keep
#: the text readable; a prefix must still match exactly one fact.
SHORT_ID = 12
MIN_PREFIX = 8


def short_id(fact_id: str) -> str:
    return fact_id[:SHORT_ID]


def resolve(marker: str, facts: Mapping[str, Mapping[str, Any]]) -> str | None:
    """The one fact id a marker names: exact, or a unique prefix; else None."""
    if marker in facts:
        return marker
    if len(marker) < MIN_PREFIX:
        return None
    matches = [fact_id for fact_id in facts if fact_id.startswith(marker)]
    return matches[0] if len(matches) == 1 else None


def render_values(text: str, facts: Mapping[str, Mapping[str, Any]]) -> str:
    """Replace every value marker with its fact's formatted value."""

    def value(match: re.Match[str]) -> str:
        fact_id = resolve(match.group(1), facts)
        return format_fact_value(facts[fact_id]) if fact_id else match.group(0)

    return VALUE_MARKER.sub(value, text)


def value_ids(text: str) -> list[str]:
    """The markers as written (possibly prefixes)."""
    return [match.group(1) for match in VALUE_MARKER.finditer(text)]


def resolved_ids(text: str, facts: Mapping[str, Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """(fact ids the text shows, markers that name no single fact)."""
    shown, unknown = [], []
    for marker in value_ids(text):
        fact_id = resolve(marker, facts)
        (shown if fact_id else unknown).append(fact_id or marker)
    return list(dict.fromkeys(shown)), unknown


def _model_owner(fact: Mapping[str, Any], run_id: str) -> str | None:
    source = fact.get("source")
    if not isinstance(source, Mapping):
        return None
    node_key = source.get("node_key")
    if (source.get("run_id") == run_id and isinstance(node_key, str) and node_key.startswith("model:")
            and source.get("result_ref") == f"model_results:{node_key.removeprefix('model:')}"):
        return node_key
    return None


def report_model_rows(facts, run_id):
    """Reassemble only the selected statistics, keeping each fitted term with its owner."""
    models = {}
    for fact in facts:
        owner = _model_owner(fact, run_id)
        if owner is None:
            continue
        field = fact.get("field", "")
        model = models.setdefault(owner, {"run_id": run_id, "model_id": owner.removeprefix("model:"), "coefficients": {}})
        if match := re.fullmatch(r"(?:inference|model)/([a-z_]+)", field):
            if type(fact["value"]) in (int, float):
                model[match[1]] = fact["value"]
        elif match := re.fullmatch(r"coefficient/(.+)/([a-z_]+)", field):
            row = model["coefficients"].setdefault(match[1], {})
            row[match[2]] = fact["value"]
    return list(models.values())


def _count_basis(value: Any) -> str:
    return value if value in ("rows", "units") else "unknown"


def model_sample_size_bases(facts: Iterable[Mapping[str, Any]], run_id: str, *, default_basis: str = "rows") -> dict[str, str]:
    """Project model owners and count bases from admitted report facts."""
    models, bases = set(), {}
    for fact in facts:
        field = fact.get("field")
        if field not in {MODEL_ID_FIELD, MODEL_SAMPLE_SIZE_FIELD, MODEL_SAMPLE_SIZE_BASIS_FIELD}:
            continue
        model = _model_owner(fact, run_id)
        if model is None:
            continue
        if field == MODEL_SAMPLE_SIZE_BASIS_FIELD:
            bases[model] = _count_basis(fact.get("value"))
        else:
            models.add(model)
    return {model: bases.get(model, default_basis) for model in sorted(models)}


def agent_sample_size_error(title: str, text: str, facts: Mapping[str, Mapping[str, Any]], run_id: str,
                            bases: Mapping[str, str], *, require_model_id: bool) -> str | None:
    """Validate explicit counts against selected facts and the full saved model scope."""
    if (has_report_sample_size_literal(title)
            or any(report_sample_size_labels(title, *match.span()) for match in VALUE_MARKER.finditer(title))):
        return "Put the sample size in the report body using a model/nobs value marker from read_reports."
    prose = CITATION_MARKER.sub(" ", text)
    written = report_sample_size_literal(VALUE_MARKER.sub(" ", prose))
    if written is not None:
        return (f"Show the sample size using a model/nobs value marker [[v:<fact id>]] from read_reports. "
                f"This line writes a count as a sample size: \"{written}\". Replace that count with its value "
                "marker or leave it out.")
    owners = {fact_id: _model_owner(fact, run_id) for fact_id, fact in facts.items()
              if fact.get("field") in {MODEL_ID_FIELD, MODEL_SAMPLE_SIZE_FIELD}}
    offset = 0
    for line in prose.splitlines(keepends=True):
        named_models: set[str] = set()
        counted_models: set[str] = set()
        for marker in VALUE_MARKER.finditer(line):
            fact_id = resolve(marker.group(1), facts) or ""
            fact = facts.get(fact_id, {})
            field, value = fact.get("field"), fact.get("value")
            owner = owners.get(fact_id)
            if field == MODEL_ID_FIELD and owner is not None and value == owner.removeprefix("model:"):
                named_models.add(owner)
            sample_size = field == MODEL_SAMPLE_SIZE_FIELD
            if sample_size and per_parameter(line[:marker.start()].rstrip(" *_`"), line[marker.end():].lstrip(" *_`")):
                return "A model/nobs count cannot report a ratio. Use the observations per parameter result."
            labels = report_sample_size_labels(prose, offset + marker.start(), offset + marker.end(),
                                                                  bound=sample_size)
            if sample_size or labels:
                if not sample_size or type(value) is not int or value < 0 or owner is None or owner not in bases:
                    return "The sample size marker must select the fitted model's registered model/nobs fact from this run."
                basis = bases[owner]
                if labels - {"sample", basis} or (basis == "units" and "units" not in labels):
                    if basis == "units":
                        return "This model reports its sample size in units. Use the model/nobs marker with the label units."
                    if basis == "rows":
                        return "This model reports its sample size in rows. Use the model/nobs marker with rows or observations."
                    return "The sample size basis is unavailable. Use the label Sample size with the model/nobs marker."
                counted_models.add(owner)
        if require_model_id and counted_models and (len(counted_models) != 1 or named_models != counted_models):
            return ("Put each sample size and the same model's model/id value marker on one line. "
                    "If that fact is outside this revision's evidence selection, omit the sample size or use a new draft.")
        offset += len(line)
    return None


# ---------------------------------------------------------------------------
# Draft


class _Index:
    """Facts by the node they describe and their field."""

    def __init__(self, facts: Iterable[Mapping[str, Any]]):
        self.by_node: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
        for fact in facts:
            self.by_node[str(fact["source"]["node_key"])][str(fact["field"])] = fact

    def node(self, key: str) -> dict[str, Mapping[str, Any]]:
        return self.by_node.get(key, {})

    def graph_node(self, suffix: str) -> dict[str, Mapping[str, Any]]:
        """Graph facts are keyed '<head hash>::model:<id>'; merge every head's."""
        merged: dict[str, Mapping[str, Any]] = {}
        for key, fields in self.by_node.items():
            if key == suffix or key.endswith(f"::{suffix}"):
                merged.update(fields)
        return merged


def _v(fact: Mapping[str, Any] | None) -> str | None:
    return f"[[v:{short_id(str(fact['id']))}]]" if fact else None


def _join(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _roles(graph: Mapping[str, Mapping[str, Any]]) -> tuple[str | None, list[str], dict[str, list[str]]]:
    """The outcome, the columns its declared edge enters as terms, and every other role's columns by role."""
    from ..lineage.role_layer import ROLE_EDGE_OP, Role

    outcome, regressors, others = None, [], defaultdict(list)
    for field, fact in sorted(graph.items()):
        match = re.fullmatch(r"param/e:role:(.+):([a-z_]+)/role", field)
        if not match:
            continue
        dropped = graph.get(field.removesuffix("/role") + "/dropped")
        if dropped and dropped.get("value") is True:
            continue
        column, role = match.group(1), fact.get("value")
        declared = Role(role) if role in Role._value2member_map_ else None
        if role == "outcome":
            outcome = column
        elif declared is None or ROLE_EDGE_OP[declared].startswith("enters_as_"):
            if column not in regressors:
                regressors.append(column)
        elif column not in others[declared.value]:
            others[declared.value].append(column)
    return outcome, regressors, dict(others)


def declared_focus(graph: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The columns the design declares as its focus, whether or not a coefficient carries their name."""
    from ..lineage.role_layer import FOCUS_ROLES

    found = []
    for field, fact in sorted(graph.items()):
        match = re.fullmatch(r"param/e:role:(.+):([a-z_]+)/role", field)
        if (match and match.group(1) not in found and fact.get("value") == match.group(2)
                and match.group(2) in {role.value for role in FOCUS_ROLES}
                and (graph.get(field.removesuffix("role") + "dropped") or {}).get("value") is not True):
            found.append(match.group(1))
    return found


_SHOWN_WARNINGS = 8


def _recorded(model: Mapping[str, Mapping[str, Any]], field: str) -> Mapping[str, Any] | None:
    fact = model.get(field)
    return fact if fact is not None and fact.get("value") is not None else None


def estimator_fact(model, fallback="model/model_type"):
    policy = model.get("model/fit_policy_version", {}).get("value")
    if type(policy) is int and policy >= 5 and model.get("model/label", {}).get("value"):
        return model["model/label"]
    return model.get(fallback)


def _method_lines(model: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """What the fit recorded about its method, as its result, Tables and exports state it."""
    facts = []
    if version := _recorded(model, "model/method_version"):
        facts.append(f"Method version {_v(version)}.")
    if excluded := _recorded(model, "model/always_treated_excluded"):
        facts.append(f"Always-treated units excluded: {_v(excluded)}.")
    if (rows := _recorded(model, "model/n_rows")) and model.get(MODEL_SAMPLE_SIZE_BASIS_FIELD, {}).get("value") == "units":
        facts.append(f"Rows in the fitted table: {_v(rows)}.")
    policy = _recorded(model, "model/fit_policy_version")
    if policy and type(policy["value"]) is int and policy["value"] >= 5:
        facts.append(f"Fit policy {_v(policy)}.")
    return [" ".join(facts), ""] if facts else []


def _limit_lines(model: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The method notice and the warnings the fit recorded."""
    notice = _recorded(model, "model/method_notice")
    warnings = [fact for field, fact in sorted(model.items(), key=lambda item: [int(part) if part.isdigit() else -1
                                                                               for part in item[0].split("/")])
                if re.fullmatch(r"inference/warnings/\d+", field) and fact.get("value")]
    more = len(warnings) - _SHOWN_WARNINGS
    notes = [f"- {_v(fact)}" for fact in ([notice] if notice else []) + warnings[:_SHOWN_WARNINGS]]
    if more > 0:
        notes.append(f"- {more} further warnings are listed in the evidence.")
    return ["### Method limits", "", *notes, ""] if notes else []


def probability_fact(fields, prefix="", key="p_value"):
    from ..contracts.model.presentation import tail_fields

    raw = fields.get(prefix + key)
    display = fields.get(prefix + key + "_display")
    logged = fields.get(prefix + "log_" + key)
    if raw and logged and display:
        tail = tail_fields({"p_value": raw["value"], "log_p_value": logged["value"]})
        if tail and display["value"] == tail["p_value_display"]:
            return display
    return raw


def _coefficient_lines(model: Mapping[str, Mapping[str, Any]]) -> list[str]:
    terms: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
    for field, fact in model.items():
        match = re.fullmatch(r"coefficient/(.+)/([a-z_]+)", field)
        if match:
            terms[match.group(1)][match.group(2)] = fact
    lines = []
    # Intercept last: the slopes are what a reader looks for first.
    for term in sorted(terms, key=lambda name: (name.lower() in {"intercept", "const", "_cons"}, list(terms).index(name))):
        stats = terms[term]
        if "estimate" not in stats:
            continue
        details = []
        if "std_error" in stats:
            details.append(f"SE {_v(stats['std_error'])}")
        if "ci_lower" in stats and "ci_upper" in stats:
            details.append(f"CI {_v(stats['ci_lower'])} to {_v(stats['ci_upper'])}")
        if "p_value" in stats:
            details.append(f"p {_v(probability_fact(stats))}")
        suffix = f" ({'; '.join(details)})" if details else ""
        lines.append(f"- **{term}**: {_v(stats['estimate'])}{suffix}")
    return lines


_FIT = (
    ("metric/r_squared", "model/r_squared", "R²"),
    ("metric/adjusted_r_squared", "model/adjusted_r_squared", "Adjusted R²"),
    ("metric/aic", None, "AIC"),
    ("metric/bic", None, "BIC"),
    ("metric/llf", None, "Log-likelihood"),
)
_SAMPLE_SIZE_LABEL = {"rows": "Observations", "units": "Units", "unknown": "Sample size"}


def _fit_line(graph: Mapping[str, Mapping[str, Any]], model: Mapping[str, Mapping[str, Any]],
              model_marker: str | None, basis: str) -> str | None:
    parts = []
    nobs = model.get(MODEL_SAMPLE_SIZE_FIELD)
    if nobs is not None and nobs.get("value") is not None:
        parts.append(f"{_SAMPLE_SIZE_LABEL[basis]} {_v(nobs)}")
    for graph_field, model_field, label in _FIT:
        fact = graph.get(graph_field) or (model.get(model_field) if model_field else None)
        if fact is not None and fact.get("value") is not None:
            parts.append(f"{label} {_v(fact)}")
    heading = f"Fit for {model_marker}" if model_marker else "Fit"
    return f"{heading}: " + " · ".join(parts) + "." if parts else None


def _test_line(fields: Mapping[str, Mapping[str, Any]]) -> str | None:
    operation = fields.get("post_estimation/operation")
    if operation is None:
        return None
    title = operation_title(f"postestimation.{operation['value']}") or str(operation["value"])
    statistic = fields.get("post_estimation/statistic")
    p_value = probability_fact(fields, "post_estimation/")
    distribution = fields.get("post_estimation/distribution")
    df_num, df_den = fields.get("post_estimation/df_num"), fields.get("post_estimation/df_den")
    terms = sorted({match.group(1) for field in fields if (match := re.fullmatch(r"post_estimation/constraints/\d+/terms/(.+)", field))})
    subject = f" of {_join(terms)}" if terms else ""
    parts = []
    if statistic is not None:
        name = str(distribution["value"]) if distribution and distribution.get("value") else "Statistic"
        if df_num is not None and df_den is not None:
            name = f"{name}({_v(df_num)}, {_v(df_den)})"
        elif df_num is not None:
            name = f"{name}({_v(df_num)})"
        parts.append(f"{name} = {_v(statistic)}")
    if p_value is not None:
        parts.append(f"p {_v(p_value)}")
    return f"- **{title}**{subject}: " + ", ".join(parts) + "." if parts else f"- **{title}**{subject}."


def draft_text(facts: list[Mapping[str, Any]], limitations: list[str]) -> str:
    """A first draft that reads like a results section, every number a marker."""
    index = _Index(facts)
    models = sorted(
        {key.removeprefix("model:") for key in index.by_node if key.startswith("model:")},
    )
    tests: dict[str, list[str]] = defaultdict(list)
    for key, fields in index.by_node.items():
        if key.startswith("workflow:") and "post_estimation/operation" in fields:
            owner = fields.get("post_estimation/model_id")
            line = _test_line(fields)
            if line:
                tests[str(owner["value"]) if owner else ""].append(line)

    # The report's title is its own field; the text starts with the models.
    lines: list[str] = []
    if not models:
        lines += ["No fitted model is recorded for this run. Add your notes here.", ""]
    for model_id in models:
        model = index.node(f"model:{model_id}")
        graph = index.graph_node(f"model:{model_id}")
        inference = model
        label = model.get("model/label")
        model_type = estimator_fact(model)
        outcome, regressors, other_roles = _roles(graph)
        heading = str(label["value"]) if label and label.get("value") else model_id
        lines += [f"## {heading}", ""]

        sentences = [f"Estimator: {_v(model_type) or model_id}."]
        if outcome:
            predictors = f"; predictors {_join([f'**{name}**' for name in regressors])}" if regressors else ""
            roles = "".join(f"; {role.replace('_', ' ')} {_join([f'**{name}**' for name in names])}"
                            for role, names in other_roles.items())
            focus = declared_focus(graph)
            named = f"; focus {_join([f'**{name}**' for name in focus])}" if focus else ""
            sentences.append(f"Outcome **{outcome}**{predictors}{named}{roles}.")
        nobs = model.get(MODEL_SAMPLE_SIZE_FIELD)
        declared_basis = model.get(MODEL_SAMPLE_SIZE_BASIS_FIELD)
        basis = _count_basis(declared_basis["value"]) if declared_basis else "rows"
        model_marker = _v(model.get(MODEL_ID_FIELD)) if len(models) > 1 else None
        covariance = inference.get("inference/covariance_estimator")
        estimated = []
        if nobs is not None and nobs.get("value") is not None:
            if basis == "unknown":
                estimated.append(f"on a sample of {_v(nobs)}")
            else:
                estimated.append(f"on {_v(nobs)} {_SAMPLE_SIZE_LABEL[basis].lower()}")
        if covariance is not None:
            estimated.append(f"with {_v(covariance)} standard errors")
        if estimated:
            lead = f"{model_marker} was estimated" if model_marker else "Estimated"
            sentences.append(f"{lead} " + " ".join(estimated) + ".")
        sentence = " ".join(sentences)[:-1]
        lines += [sentence + ".", "", *_method_lines(model)]

        coefficients = _coefficient_lines(model)
        if coefficients:
            level = model.get("inference/confidence_level")
            lines += [f"### Estimates{f' (CI at {_v(level)})' if level else ''}", "", *coefficients, ""]
        fit = _fit_line(graph, model, model_marker, basis)
        if fit:
            lines += [fit, ""]
        if tests.get(model_id):
            lines += ["### Tests", "", *tests.pop(model_id), ""]
        lines += _limit_lines(model)
    remaining = [line for group in tests.values() for line in group]
    if remaining:
        lines += ["## Other tests", "", *remaining, ""]
    # Limits are kept with the record and printed by the panel and exports.
    del limitations
    return "\n".join(lines).rstrip() + "\n"
