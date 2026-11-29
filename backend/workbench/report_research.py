"""Assemble an editable research draft from admitted report evidence."""
from collections import defaultdict
import re

from .report_view_model import logit_main_effects
from .services.manual_report_text import draft_text, short_id


def _marker(fact):
    if fact is None or fact["value"] is None:
        return "—"
    return f"[[v:{short_id(fact['id'])}]]"


def _row(cells):
    return "| " + " | ".join(str(cell).replace("\n", " ").replace("|", r"\|") for cell in cells) + " |"


def _table(columns, records):
    keys = [key for key in columns if any(record.get(key) and record[key]["value"] is not None for record in records)]
    if not keys:
        return []
    return [_row(columns[key] for key in keys), _row("---" for key in keys),
            *[_row(_marker(record.get(key)) for key in keys) for record in records], ""]


def _plain_column(expression):
    # Admit only plain identifiers or the writer's literal Patsy Q wrapper.
    match = re.fullmatch(r"""(?:([A-Za-z_]\w*)|Q\((['"])([A-Za-z_]\w*)\2\))""", expression.strip())
    return (match[1] or match[3]) if match else None


def _registered_design(graph):
    designs = set()
    roles = defaultdict(set)
    for field, fact in graph.items():
        role = re.fullmatch(r"param/e:role:(.+):([^/]+)/role", field)
        if role and fact["value"] == role[2]:
            if graph.get(field.removesuffix("role") + "dropped", {}).get("value") is not True:
                roles[role[2]].add(role[1])
        if field.endswith("/y") and isinstance(fact["value"], str):
            prefix = field[:-2] + "/x/"
            xs = [value["value"] for key, value in graph.items() if key.startswith(prefix)]
            if xs and all(isinstance(x, str) for x in xs):
                designs.add((fact["value"], frozenset(xs)))
    if roles:
        if len(roles["outcome"]) != 1:
            return None
        xs = set().union(*(roles[key] for key in ("focal", "covariates", "treatment", "explanatory_unspecified")))
        designs.add((next(iter(roles["outcome"])), frozenset(xs)))
    return next(iter(designs)) if len(designs) == 1 else None


def _linear_associations(model, graph, coefficients):
    if model.get("model/model_type", {}).get("value") not in {"ols", "ols_robust"}:
        return []
    formula = model.get("inference/formula", {}).get("value")
    if not isinstance(formula, str) or formula.count("~") != 1:
        return []
    lhs, rhs = formula.split("~")
    outcome = _plain_column(lhs)
    predictors = [_plain_column(term) for term in rhs.split("+")]
    if not outcome or None in predictors or len(set(predictors)) != len(predictors):
        return []
    if _registered_design(graph) != (outcome, set(predictors)):
        return []
    if set(coefficients) - {"Intercept"} != set(predictors):
        return []
    units = {}
    for key, fact in graph.items():
        role = re.fullmatch(r"param/e:role:([^:]+):([^/]+)/unit", key)
        if not role or not isinstance(fact["value"], str) or not fact["value"].strip():
            continue
        prefix = key.removesuffix("unit")
        if graph.get(prefix + "role", {}).get("value") == role[2] and not graph.get(prefix + "dropped", {}).get("value"):
            # Multiple role records do not uniquely establish the unit.
            units[role[1]] = "" if role[1] in units else f" ({_marker(fact)})"
    lines = []
    for term in predictors:
        fact = coefficients[term].get("estimate")
        if not fact or type(fact["value"]) not in (float, int):
            continue
        other = [name for name in predictors if name != term]
        condition = ""
        if len(other) == 1:
            condition = f" at the same value of **{other[0]}**"
        elif other:
            condition = " with the other predictors held fixed"
        change = fact["value"]
        direction = "higher" if change > 0 else "lower"
        comparison = f"a {direction} fitted mean" if change else "no change in the fitted mean"
        uncertainty = []
        if all(coefficients[term].get(key, {}).get("value") is not None for key in ("ci_lower", "ci_upper")):
            uncertainty.append(f"CI {_marker(coefficients[term]['ci_lower'])} to {_marker(coefficients[term]['ci_upper'])}")
        if coefficients[term].get("p_value", {}).get("value") is not None:
            uncertainty.append(f"p {_marker(coefficients[term]['p_value'])}")
        details = ", ".join([f"estimated change {_marker(fact)}", *uncertainty])
        lines.append(f"A one-unit increase in **{term}**{units.get(term, '')} is associated with {comparison} for **{outcome}**{units.get(outcome, '')}"
                     f"{condition} ({details}).")
    return lines


def research_draft(facts, limitations, figures):
    models = defaultdict(dict)
    estimates = defaultdict(dict)
    graph_heads = defaultdict(lambda: defaultdict(dict))
    tests = defaultdict(dict)
    pairs = defaultdict(lambda: defaultdict(dict))
    for fact in facts:
        field = fact["field"]
        node = fact["source"]["node_key"]
        if node.startswith("model:") and fact["source"]["result_ref"] == "model_results:" + node.removeprefix("model:"):
            models[node][field] = fact
            match = re.fullmatch(r"coefficient/(.+)/(estimate|std_error|ci_lower|ci_upper|p_value)", field)
            if match:
                estimates[node, match[1]][match[2]] = fact
        if fact["source"]["result_ref"] == "graph.json" and field.startswith("param/"):
            graph_heads[node.split("::")[-1]][node][field] = fact
        match = re.fullmatch(r"statistical_evidence/results/(\d+)/(.+)", field)
        if match:
            tests[int(match[1])][match[2]] = fact
            pair = re.fullmatch(r"comparisons/(\d+)/(.+)", match[2])
            if pair:
                pairs[int(match[1])][int(pair[1])][pair[2]] = fact

    fit_fields = {key: next(iter(heads.values())) for key, heads in graph_heads.items() if len(heads) == 1}
    abstract = []
    for node, model in models.items():
        label = _marker(model.get("model/model_type"))
        if len(models) > 1:
            label += f" ({_marker(model.get('model/id'))})"
        nobs = model.get("model/nobs")
        basis = model.get("inference/nobs_basis", {}).get("value", "rows")
        count_label = {"rows": "observations", "units": "units"}.get(basis)
        if nobs and nobs["value"] is not None:
            count = f"{_marker(nobs)} {count_label}" if count_label else f"sample size {_marker(nobs)}"
            abstract.append(f"The {label} model used {count}.")
        elif model.get("model/model_type"):
            abstract.append(f"The fitted model was {_marker(model['model/model_type'])}.")
        if model.get("model/model_type", {}).get("value") == "logit":
            abstract.append("Coefficients describe the log-odds of the modeled event. The corresponding probability change depends on the starting probability.")
        coefficients = {term: stats for (owner, term), stats in estimates.items() if owner == node}
        findings = _linear_associations(model, fit_fields.get(node, {}), coefficients)
        if findings:
            abstract.extend(findings[:2])
        else:
            rows = [(term, stats) for term, stats in coefficients.items()
                    if term.lower() not in {"intercept", "const", "_cons"} and stats.get("estimate", {}).get("value") is not None]
            design = _registered_design(fit_fields.get(node, {}))
            effects = (logit_main_effects(coefficients, design[1]) if design and
                       model.get("model/model_type", {}).get("value") == "logit" else {})
            for term, stats in rows[:2]:
                sentence = f"The fitted coefficient for **{term}** was {_marker(stats['estimate'])}"
                column, level = effects.get(term, (None, None))
                if level is not None:
                    sentence = (f"With the other predictors held fixed, the estimated log-odds difference for "
                                f"**{column} = {level}** versus the fitted reference category was {_marker(stats['estimate'])}")
                elif column is not None:
                    sentence = (f"With the other predictors held fixed, the estimated change in log-odds "
                                f"per additional unit of **{column}** was {_marker(stats['estimate'])}")
                if all(stats.get(key, {}).get("value") is not None for key in ("ci_lower", "ci_upper")):
                    sentence += f" (CI {_marker(stats['ci_lower'])} to {_marker(stats['ci_upper'])})"
                if stats.get("p_value", {}).get("value") is not None:
                    sentence += f", p {_marker(stats['p_value'])}"
                abstract.append(sentence + ".")
        if abstract:
            break
    if not abstract and tests:
        for test in list(tests.values())[:2]:
            details = [f"{label} {_marker(test[key])}" for key, label in (("statistic", "statistic"), ("p_value", "p"))
                       if test.get(key, {}).get("value") is not None]
            abstract.append(f"The registered {_marker(test.get('test_type'))} result" +
                            (f" gives {', '.join(details)}." if details else " is reported below."))
    if not abstract:
        abstract.append("No fitted model or registered statistical test is available to summarize.")
    lines = ["## Abstract", "", *abstract, "", "## Research question and design", "",
             "Author to supply the research question, target population, data source and sampling design.", ""]
    for node, fields in models.items():
        formula = fields.get("inference/formula") or fields.get("inference/fixed_effects_formula")
        if formula:
            lines += [f"Recorded formula for {_marker(fields.get('model/id'))}: {_marker(formula)}.", ""]
        for field, outcome in fit_fields.get(node, {}).items():
            if not field.endswith("/y"):
                continue
            prefix = field[:-2] + "/x/"
            predictors = [fact for key, fact in fit_fields.get(node, {}).items() if key.startswith(prefix)]
            sentence = f"The recorded outcome for {_marker(fields.get('model/id'))} is {_marker(outcome)}"
            if predictors:
                sentence += ", with predictors " + ", ".join(_marker(fact) for fact in predictors)
            lines += [sentence + ".", ""]
    # The table below carries the coefficients. Preserve the estimator, sample,
    # fit and registered workflow tests from the shared results narrative.
    summary_facts = [fact for fact in facts if not fact["field"].startswith("coefficient/")]
    model_sections = re.sub(r"(?m)^(#{2,3}) ", r"#\1 ", draft_text(summary_facts, limitations).strip())
    lines += ["## Results", "", model_sections, ""]
    if estimates:
        for node, model in models.items():
            level = model.get("inference/confidence_level")
            if level and level["value"] is not None:
                lines += [f"Recorded confidence level for {_marker(model.get('model/id'))}: {_marker(level)}.", ""]
        lines += ["### Estimates", "",
                  _row(["Model", "Term", "Estimate", "SE", "CI lower", "CI upper", "Test"]),
                  _row(["---"] * 7)]
        for (node, term), stats in estimates.items():
            cells = [_marker(stats.get(key)) for key in ("estimate", "std_error", "ci_lower", "ci_upper")]
            p_value = _marker(stats.get("p_value"))
            cells.append("p " + p_value if p_value != "—" else p_value)
            lines.append(_row([_marker(models[node].get("model/id")), term, *cells]))
        lines.append("")
    if tests:
        lines += ["### Registered statistical tests", "",
                  "Each row describes a test of the stated comparison. Effect sizes use the measure recorded for that test.", ""]
        columns = {"test_id": "Comparison", "test_type": "Test", "statistic": "Statistic", "p_value": "p",
                   "effect_size/effect_size_name": "Effect measure", "effect_size/value": "Estimated effect",
                   "effect_size": "Effect size"}
        lines.extend(_table(columns, [tests[index] for index in sorted(tests)]))
        for idx, result in sorted(tests.items()):
            for field, fact in result.items():
                if field.startswith(("warnings/", "assumptions/")):
                    label = "Warning" if field.startswith("warnings/") else "Assumption"
                    lines.append(f"- {label} for {_marker(result.get('test_id'))}: {_marker(fact)}")
            comparisons = [row for _, row in sorted(pairs[idx].items())]
            if comparisons:
                lines += ["", f"Pairwise comparisons for {_marker(result.get('test_id'))}", ""]
                lines.extend(_table({"group1": "Group A", "group2": "Group B", "mean_difference": "Mean difference",
                                     "statistic": "Statistic", "ci_low": "CI lower", "ci_high": "CI upper",
                                     "p_value": "Adjusted p", "correction": "Correction",
                                     "effect_size/effect_size_name": "Effect measure", "effect_size/value": "Effect"}, comparisons))
    lines += ["", "## Interpretation and limitations", "",
              "Author to interpret the estimates on the scale of the fitted model and discuss whether their uncertainty allows substantively different conclusions.",
              "", "Describe how selection, measurement and possible confounding affect the interpretation and scope of the findings.", ""]
    return "\n".join(lines)
