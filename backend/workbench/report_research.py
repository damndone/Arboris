"""Assemble an editable research draft from admitted report evidence."""
from collections import defaultdict
import re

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


def research_draft(facts, limitations, figures):
    models = defaultdict(dict)
    estimates = defaultdict(dict)
    fit_fields = defaultdict(dict)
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
            fit_fields[node.split("::")[-1]][field] = fact
        match = re.fullmatch(r"statistical_evidence/results/(\d+)/(.+)", field)
        if match:
            tests[int(match[1])][match[2]] = fact
            pair = re.fullmatch(r"comparisons/(\d+)/(.+)", match[2])
            if pair:
                pairs[int(match[1])][int(pair[1])][pair[2]] = fact

    lines = ["## Research question and design", "",
             "Author to supply the research question, target population, data source and sampling design.", ""]
    for node, fields in models.items():
        formula = fields.get("inference/formula") or fields.get("inference/fixed_effects_formula")
        if formula:
            lines += [f"Recorded formula for {_marker(fields.get('model/id'))}: {_marker(formula)}.", ""]
        for field, outcome in fit_fields[node].items():
            if not field.endswith("/y"):
                continue
            prefix = field[:-2] + "/x/"
            predictors = [fact for key, fact in fit_fields[node].items() if key.startswith(prefix)]
            sentence = f"The recorded outcome for {_marker(fields.get('model/id'))} is {_marker(outcome)}"
            if predictors:
                sentence += ", with predictors " + ", ".join(_marker(fact) for fact in predictors)
            lines += [sentence + ".", ""]
    lines += ["## Results", "", draft_text(facts, limitations).strip(), ""]
    if estimates:
        lines += ["### Coefficient table", "",
                  "Each row gives the estimate for one term in its fitted model. Intervals and standard errors follow the saved fit.", "",
                  _row(["Model", "Term", "Estimate", "SE", "CI lower", "CI upper", "p"]),
                  _row(["---"] * 7)]
        for (node, term), stats in estimates.items():
            lines.append(_row([_marker(models[node].get("model/id")), term,
                               *[_marker(stats.get(key)) for key in ("estimate", "std_error", "ci_lower", "ci_upper", "p_value")]]))
        lines.append("")
        for (node, term), stats in estimates.items():
            lower, upper = stats.get("ci_lower"), stats.get("ci_upper")
            if lower and upper and all(type(f["value"]) in (int, float) for f in (lower, upper)):
                lo, hi = lower["value"], upper["value"]
                if lo <= hi:
                    position = "includes zero" if lo <= 0 <= hi else ("lies above zero" if lo > 0 else "lies below zero")
                    lines.append(f"For {_marker(models[node].get('model/id'))}, the reported interval for **{term}** "
                                 f"({_marker(lower)} to {_marker(upper)}) {position}.")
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
    if figures:
        lines += ["", "### Figures", ""]
        lines.extend(f"- {figure['artifact_id']} — author to describe the axes, units and pattern relevant to the research question."
                     for figure in figures)
    lines += ["", "## Interpretation and limitations", "",
              "Author to interpret the estimates on the scale of the fitted model and discuss whether their uncertainty allows substantively different conclusions.",
              "", "Describe how selection, measurement and possible confounding affect the interpretation and scope of the findings.", ""]
    return "\n".join(lines)
