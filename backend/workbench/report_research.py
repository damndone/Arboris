"""Assemble an editable research draft from admitted report evidence."""
from collections import defaultdict
from itertools import chain
import hashlib
import math
import re
import sys

from .contracts.model.presentation import parameter_label
from .formula_terms import categorical_level, public_term
from .term_labels import term_display_label
from .report_view_model import additive_count_terms, logit_main_effects
from .services.manual_report_text import declared_focus, draft_text, estimator_fact, format_number, probability_fact, short_id


def _marker(fact):
    if fact is None or fact["value"] is None:
        return "—"
    return f"[[v:{short_id(fact['id'])}]]"


def _row(cells):
    return "| " + " | ".join(str(cell).replace("\n", " ").replace("|", r"\|") for cell in cells) + " |"


def _table(columns, records, *, assumption_sources=None):
    keys = [key for key in columns if any(record.get(key) and record[key]["value"] is not None for record in records)]
    if not keys:
        return []
    labels = [columns[key] for key in keys]
    rows = [[_marker(record.get(key)) for key in keys] for record in records]
    if assumption_sources:
        labels.append("Shared assumption sources")
        for row, sources in zip(rows, assumption_sources, strict=True):
            row.append(" ".join(f"[[c:{fact['id']}]]" for fact in sources))
    return [_row(labels), _row("---" for _ in labels), *[_row(row) for row in rows], ""]


def _plain_column(expression):
    match = re.fullmatch(r"""(?:([A-Za-z_]\w*)|Q\((['"])([A-Za-z_]\w*)\2\))""", expression.strip())
    return (match[1] or match[3]) if match else None


def _top_level(text, separator):
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        depth += (char in "([") - (char in ")]")
        if char == separator and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    return [*parts, text[start:]]


def _term_label(term):
    return re.sub(r"""Q\((['"])(.+?)\1\)""", r"\2", term.strip())


def _listing(names):
    names = [f"**{name}**" for name in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _specification_sentence(model, formula, has_intercept):
    """The recorded formula said in words, with the formula itself cited; None when it cannot be read."""
    left, separator, right = str(formula["value"]).partition("~")
    outcome = _term_label(left)
    if not separator or not outcome or "~" in outcome:
        return None
    regressors, instrumented = [], []
    for term in (part.strip() for part in _top_level(right, "+")):
        if term in {"", "0", "1", "-1"}:
            continue
        bracket = re.fullmatch(r"\[(.+?)~(.+)\]", term)
        if bracket:
            endogenous = [_term_label(name) for name in _top_level(bracket[1], "+") if name.strip()]
            instruments = [_term_label(name) for name in _top_level(bracket[2], "+") if name.strip()]
            regressors += endogenous
            instrumented.append(f"{_listing(endogenous)} instrumented by {_listing(instruments)}")
        elif "~" in term:
            return None
        else:
            regressors.append(_term_label(term))
    if not regressors:
        return None
    sentence = f"The specification for {_marker(model)} models **{outcome}** as a function of {_listing(regressors)}"
    extras = instrumented + (["an intercept"] if has_intercept else [])
    if extras:
        sentence += ", with " + " and ".join(extras)
    return sentence + f" [[c:{formula['id']}]]."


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


def _count_ratio_rows(model, graph, coefficients):
    design = _registered_design(graph)
    if not design:
        return {}
    terms = additive_count_terms(coefficients) & additive_count_terms(design[1])
    rows = {}
    for term in coefficients:
        if term not in terms:
            continue
        values = [model.get(f"model/count_ratios/{term}/{field}") for field in
                  ("estimate", "lower", "upper", "percent_change", "percent_lower", "percent_upper")]
        if all(values[:3]):
            rows[term] = values
    return rows


def _count_finding(rows, graph):
    outcome, predictors = _registered_design(graph)
    term = next((name for name in rows if _plays_focus_role(graph, name)), None)
    if term is None:
        return "No focal predictor was declared. " + " ".join(
            _count_sentence(outcome, name, predictors, values) for name, values in list(rows.items())[:2])
    return _count_sentence(outcome, term, predictors, rows[term])


def _count_sentence(outcome, term, predictors, values):
    ratio, low, high, pct, pct_low, pct_high = values
    controls = predictors - {term}
    condition = ""
    single_control = next(iter(controls)) if len(controls) == 1 else None
    if single_control and single_control.isidentifier():
        condition = f" at the same value of **{single_control}**"
    elif controls:
        condition = " with the other predictors held fixed"
    if all((pct, pct_low, pct_high)):
        sign = "+" if pct["value"] > 0 else ""
        return (f"For a one-unit increase in **{term}**{condition}, the estimated change in the expected count "
                f"of **{outcome}** was {sign}{_marker(pct)}% (95% CI {_marker(pct_low)}% to {_marker(pct_high)}%).")
    return (f"A one-unit increase in **{term}**{condition} was associated with an expected count multiplier "
            f"of {_marker(ratio)} for **{outcome}** (95% CI {_marker(low)} to {_marker(high)}).")


def _count_interval_note(low, high):
    if any(format_number(bound["value"]) == "1" for bound in (low, high)):
        return ""
    if high["value"] < 1:
        return ", below 1"
    if low["value"] > 1:
        return ", above 1"
    return ", includes 1"


def _focus_sentence(graph):
    """The declared focus when no coefficient carries its name, such as the cohort behind an average effect."""
    focus = [f"**{name}**" for name in declared_focus(graph)]
    return f"The declared focus is {' and '.join(focus)}." if focus else "No focal predictor was declared for this model."


def _plays_focus_role(graph, term):
    """Whether the term's recorded, undropped role is one the design declares as its focus."""
    from .lineage.role_layer import FOCUS_ROLES

    term = (categorical_level(term) or (public_term(term),))[0]
    return any(graph.get(f"param/e:role:{term}:{role.value}/role", {}).get("value") == role.value
               and graph.get(f"param/e:role:{term}:{role.value}/dropped", {}).get("value") is not True
               for role in FOCUS_ROLES)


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
    if len(predictors) > 1 and any(
        not any(graph.get(f"param/e:role:{term}:{role}/role", {}).get("value") == role
                and not graph.get(f"param/e:role:{term}:{role}/dropped", {}).get("value")
                for role in ("focal", "covariates", "treatment"))
        for term in predictors
    ):
        return []
    units = {}
    for key, fact in graph.items():
        role = re.fullmatch(r"param/e:role:([^:]+):([^/]+)/unit", key)
        if not role or not isinstance(fact["value"], str) or not fact["value"].strip():
            continue
        prefix = key.removesuffix("unit")
        if graph.get(prefix + "role", {}).get("value") == role[2] and not graph.get(prefix + "dropped", {}).get("value"):
            units[role[1]] = "" if role[1] in units else f" ({_marker(fact)})"
    lines = []
    for term in sorted(predictors, key=lambda name: not _plays_focus_role(graph, name)):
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


def _registered_changes(facts):
    groups = defaultdict(dict)
    for fact in facts:
        source = fact["source"]
        artifacts = source.get("artifact_ids", [])
        if (fact["field"].startswith("post_estimation/") and source["node_key"].startswith("workflow:")
                and source["result_ref"].startswith("workflow:") and len(artifacts) == 1):
            groups[(source["run_id"], source["result_ref"], artifacts[0])][fact["field"].split("/", 1)[1]] = fact
    return [g for g in groups.values() if all(g.get(key, {}).get("value") == value for key, value in (
        ("operation", "discrete_change"), ("model_type", "logit"), ("scale", "response_probability"),
        ("at", "observed_average")))]


def _yuan_shift(label, delta):
    match = re.fullmatch(r"[^()（）]+[（(](元|千元|万元)人民币[)）]", label.strip()) if isinstance(label, str) else None
    if match and type(delta) in (int, float):
        yuan = delta * {"元": 1, "千元": 1000, "万元": 10000}[match[1]]
        if abs(yuan) <= sys.float_info.max:
            return yuan
    return None


def _display_label(change, key):
    value = change.get(key)
    return value.strip() if isinstance(value, str) else ""


def _has_probability_interval(values):
    if values.get("interval_method") != "pointwise_delta_wald":
        return False
    fields = ("ci_lower", "ci_upper", "level", "estimate", "std_error")
    lower, upper, level, estimate, se = (values.get(key) for key in fields)
    if any(type(v) not in (float, int) or not abs(v) <= sys.float_info.max / 100
           for v in (lower, upper, level, estimate, se)):
        return False
    if not (0 < level < 1 and lower <= estimate <= upper and se > 0):
        return False
    df = values.get("df")
    if values.get("distribution") == "t":
        return type(df) in (float, int) and 0 < df <= sys.float_info.max
    return values.get("distribution") == "z" and df is None


def _interval_text(level, lower, upper, distribution, df):
    reference = f"t, df {df}" if distribution == "t" else "z"
    return f"{level}% pointwise delta-Wald CI ({reference}) {lower} to {upper} percentage points"


def composed_probability_rows(changes):
    """Present the typed, selected results already admitted by report composition."""
    rows = []
    if not isinstance(changes, list) or len(changes) > 24:
        return rows
    for change in changes:
        if not isinstance(change, dict) or any(change.get(k) != v for k, v in (
            ("schema_version", "workbench.postestimation.result/v1"), ("operation", "discrete_change"),
            ("model_type", "logit"), ("scale", "response_probability"), ("at", "observed_average"),
        )):
            continue
        if any(not isinstance(change.get(key), str) or not change[key].strip()
               for key in ("source_run_id", "source_artifact_id", "model_run_id", "model_id", "variable", "outcome")):
            continue
        estimate, se, delta = (change.get(key) for key in ("estimate", "std_error", "delta"))
        nobs = change.get("nobs")
        if (type(nobs) is not int or nobs <= 0 or
                any(type(x) not in (float, int) or not abs(x) <= sys.float_info.max for x in (estimate, se, delta)) or
                abs(estimate) > 1 or se < 0 or se > sys.float_info.max / 100):
            continue
        variable = change["variable"]
        variable_label = _display_label(change, "variable_label")
        if variable_label:
            variable += f" ({variable_label})"
        outcome = change["outcome"] + " = 1"
        event = _display_label(change, "outcome_event_label")
        if event:
            outcome = f"{event} ({outcome})"
        yuan = _yuan_shift(variable_label, delta)
        shift = yuan if yuan is not None else delta
        interval = ""
        if _has_probability_interval(change):
            displayed = [format_number(100 * change[k]) for k in ("level", "ci_lower", "ci_upper")]
            df = format_number(change["df"]) if change["distribution"] == "t" else ""
            interval = _interval_text(*displayed, change["distribution"], df)
        rows.append({
            "interval": interval, "model": change["model_id"], "fit_run": change["model_run_id"],
            "variable": variable, "outcome": outcome,
            "shift": ("+" if shift > 0 else "") + format_number(shift) + (" yuan" if yuan is not None else " recorded units"),
            "estimate": ("+" if estimate > 0 else "") + format_number(100 * estimate),
            "se": format_number(100 * se), "nobs": nobs,
            "direction": "higher" if estimate > 0 else "lower" if estimate < 0 else "unchanged",
            "source_run": change["source_run_id"], "artifact": change["source_artifact_id"],
        })
    return rows


def probability_change_display_facts(facts, *, capacity):
    """Bound display values to immutable raw evidence, after its fingerprint is made."""
    derived = []
    groups = _registered_changes(facts)
    for group in groups:
        if len(derived) + 2 > capacity:
            break
        for key in ("estimate", "std_error"):
            raw = group.get(key)
            if not raw or type(raw["value"]) not in (int, float) or not math.isfinite(100 * raw["value"]):
                continue
            field = raw["field"] + "_percentage_points"
            identity = hashlib.sha256((raw["id"] + ":percentage_points/v1").encode()).hexdigest()
            derived.append({**raw, "id": "f_" + identity, "field": field,
                            "label": raw["label"] + " (percentage points)", "value": 100 * raw["value"]})
    for group in groups:
        if len(derived) >= capacity:
            break
        label = group.get("variable_label", {}).get("value")
        delta = group.get("delta")
        yuan = _yuan_shift(label, delta["value"]) if delta else None
        if yuan is None:
            continue
        identity = hashlib.sha256((delta["id"] + ":" + label + ":yuan/v1").encode()).hexdigest()
        derived.append({**delta, "id": "f_" + identity, "field": "post_estimation/delta_yuan",
                        "label": "Shift in yuan", "value": yuan})
    for group in groups:
        if len(derived) + 3 > capacity:
            break
        if not _has_probability_interval({key: fact["value"] for key, fact in group.items()}):
            continue
        for key, suffix in (("level", "_percent"), ("ci_lower", "_percentage_points"), ("ci_upper", "_percentage_points")):
            raw = group[key]
            identity = hashlib.sha256((raw["id"] + ":" + suffix + "/v1").encode()).hexdigest()
            derived.append({**raw, "id": "f_" + identity, "field": raw["field"] + suffix,
                            "label": raw["label"] + (" (%)" if key == "level" else " (percentage points)"),
                            "value": 100 * raw["value"]})
    return derived


def _probability_changes(facts, fit_fields):
    owners = set()
    rows = []
    abstract = []
    for group in _registered_changes(facts):
        required = ("model_id", "variable", "outcome", "delta", "estimate_percentage_points", "std_error_percentage_points", "nobs")
        if any(group.get(field, {}).get("value") is None for field in required):
            continue
        model, variable, outcome, delta, estimate, se, nobs = [_marker(group[key]) for key in required]
        if group.get("variable_label", {}).get("value"):
            variable += " (" + _marker(group["variable_label"]) + ")"
        if group.get("outcome_label", {}).get("value"):
            outcome = _marker(group["outcome_label"]) + f" ({outcome} = 1)"
        else:
            outcome += " = 1"
        shift = (f"{_marker(group['delta_yuan'])} yuan" if group.get("delta_yuan")
                 else f"{delta} in the units recorded in the data")
        condition = "the remaining predictors held at their observed values"
        run_id = group.get("model_run_id", {}).get("value")
        if run_id:
            owners.add((run_id, group["model_id"]["value"]))
            graph = fit_fields.get("model:" + group["model_id"]["value"], {})
            if graph and all(fact["source"]["run_id"] == run_id for fact in graph.values()):
                design = _registered_design(graph)
                term = group["variable"]["value"]
                if design and design[0] == group["outcome"]["value"] and term in design[1]:
                    controls = sorted(design[1] - {term})
                    if len(controls) == 1 and _plain_column(controls[0]) == controls[0]:
                        condition = f"**{controls[0]}** held at its observed value"
        interval = ""
        interval_fields = ("level_percent", "ci_lower_percentage_points", "ci_upper_percentage_points")
        if all(key in group for key in interval_fields) and _has_probability_interval(
                {key: fact["value"] for key, fact in group.items()}):
            interval = _interval_text(*(_marker(group[key]) for key in interval_fields),
                                      group["distribution"]["value"], _marker(group.get("df")))
        rows.append([model, outcome, variable, shift, estimate, se, nobs, interval])
        change = group["estimate_percentage_points"]["value"]
        direction = "higher" if change > 0 else "lower" if change < 0 else "unchanged"
        interval_clause = f"{interval}, " if interval else ""
        abstract.append(f"With a shift of {shift} in {variable} at each observed row and {condition}, "
                        f"the average predicted probability of {outcome} was {direction} "
                        f"(change {estimate} percentage points, SE {se} percentage points, "
                        f"{interval_clause}{nobs} observations). "
                        "This model-based association alone cannot establish a causal effect.")
    if not rows:
        return [], [], owners
    columns = ["Model", "Outcome", "Predictor", "Shift", "Change (percentage points)",
               "SE (percentage points)", "Observations"]
    has_interval = any(row[-1] for row in rows)
    if has_interval:
        columns.append("Pointwise confidence interval")
    table = [_row(row[:-1] + ([row[-1] or "—"] if has_interval else [])) for row in rows]
    notes = [] if has_interval else ["A pointwise confidence interval is unavailable for these changes.", ""]
    return abstract, ["### Average probability change", "", _row(columns), _row(["---"] * len(columns)),
                      *table, "", *notes], owners


def _honest_did_section(facts, models):
    from .contracts.model.result_envelope_registry import declaration_for

    fields = {f["field"].removeprefix("family/"): f for f in facts
              if f["field"].startswith("family/") and f["source"]["node_key"] == "run"
              and f["source"]["result_ref"] == "family_evidence"}

    def value(key):
        return fields.get(key, {}).get("value")

    model_id, family = value("model_id"), value("model_type")
    model = models.get(f"model:{model_id}", {})
    identity = model.get("model/id", {})
    declaration = declaration_for(family)
    if not declaration or not any(field.kind == "honest_did" for field in declaration.fields):
        return []
    run_id = identity.get("source", {}).get("run_id")
    if (not run_id or value("evidence_ref/run_id") != run_id or identity.get("value") != model_id
            or value("evidence_ref/model_id") != model_id or model.get("model/model_type", {}).get("value") != family
            or value("evidence_ref/path") != declaration.evidence_document
            or value("evidence_ref/artifact_id") != family or not re.fullmatch(r"[0-9a-f]{64}", str(value("evidence_ref/sha256")))
            or any(f["source"]["run_id"] != run_id for f in fields.values())
            or sum(m.get("model/model_type", {}).get("value") == family for m in models.values()) != 1):
        return []
    for field in ("estimate", "std_error"):
        aggregate = value("overall/" + field)
        if type(aggregate) not in (int, float) or model.get(f"coefficient/ATT/{field}", {}).get("value") != aggregate:
            return []
    lines = ["### HonestDiD sensitivity", "",
             f"Model {_marker(identity)}. Source document {_marker(fields['evidence_ref/path'])}.", ""]
    if not any(key.startswith("honest_did/") for key in fields):
        return [*lines, "No HonestDiD sensitivity result was recorded.", ""]
    refusal = fields.get("honest_did/rm/notice")
    if (refusal and refusal["value"] and refusal["value"] == value("honest_did/sd/notice")
            and value("honest_did/rm/status") == value("honest_did/sd/status") == "not_available"
            and value("honest_did/rm/reason") == value("honest_did/sd/reason")):
        return [*lines, _marker(refusal), ""]
    lines += ["The target is the post-treatment average across event times. The intervals depend on the stated "
              "limits on departures from parallel trends. They cannot establish that parallel trends hold.", "",
              "The saved report evidence does not specify the confidence level for these intervals.", ""]
    for track, name, grid, parameter in (("rm", "Relative magnitude", "mbar_grid", "Mbar"),
                                         ("sd", "Smoothness", "m_grid", "M")):
        prefix = f"honest_did/{track}/"
        status = value(prefix + "status")
        lines += [f"**{name}**", ""]
        if status != "ok":
            reason = fields.get(prefix + "reason")
            lines += ["No interval is available" + (f" ({_marker(reason)})." if reason and reason["value"] else "."), ""]
            continue
        if track == "rm":
            lines += ["Mbar bounds post-treatment trend violations relative to the largest pre-treatment violation. "
                      "The reported endpoints span the accepted grid values.", ""]
        elif value(prefix + "method") == "FLCI":
            lines += [f"{_marker(fields[prefix + 'method'])} gives a fixed-length confidence interval. "
                      "M bounds the change in slope of the untreated trend difference.", ""]
        rows = []
        zero_findings = defaultdict(list)
        for key, setting in fields.items():
            match = re.fullmatch(re.escape(prefix + grid) + r"/(\d+)", key)
            if not match:
                continue
            base = prefix + "post_average/results/" + match[1] + "/"
            lower, upper = value(base + "lb"), value(base + "ub")
            bound = setting["value"]
            if type(bound) not in (int, float) or not math.isfinite(bound) or bound < 0:
                continue
            limits = "Endpoints unavailable"
            recorded_bound = value(base + parameter)
            if (type(recorded_bound) in (int, float) and recorded_bound == bound
                    and all(type(v) in (int, float) and math.isfinite(v) for v in (lower, upper))
                    and lower <= upper):
                limits = f"{_marker(fields[base + 'lb'])} to {_marker(fields[base + 'ub'])}"
                if lower > 0 or upper < 0:
                    finding = "reported bounds exclude zero"
                elif track == "sd" and value(prefix + "method") == "FLCI":
                    finding = "the interval includes zero"
                elif lower == 0 or upper == 0:
                    finding = "zero is a reported endpoint"
                else:
                    finding = "reported endpoints span zero"
                zero_findings[finding].append((bound, _marker(setting)))
            rows.append((int(match[1]), _row([_marker(setting), limits])))
        if zero_findings:
            findings = [f"{finding} at {parameter} = " + ", ".join(marker for _, marker in sorted(settings))
                        for finding, settings in zero_findings.items()]
            lines += ["On the recorded grid, " + ", and ".join(findings) + ".", ""]
        if rows:
            lines += [_row([parameter, "Post-average interval bounds"]), _row(["---", "---"]),
                      *[row for _, row in sorted(rows)], ""]
        else:
            lines += ["No matched sensitivity settings and interval bounds were recorded.", ""]
    return lines


def _role(model, term):
    return model.get(f"model/parameter_roles/{term}", {}).get("value")


def _effect_term(model, term):
    role = _role(model, term)
    return (role in ("slope", "aggregate", "treatment_contrast") if role is not None else
            term.lower() not in {"intercept", "const", "_cons"})


def _estimate_label(model, term):
    role = _role(model, term)
    if role == "aggregate" and model.get("model/aggregate_label"):
        return _marker(model["model/aggregate_label"])
    if role == "treatment_contrast":
        return "Treatment contrast"
    return parameter_label(term_display_label(term) if not role or role == "slope" else term, role)


def research_draft(facts, limitations, figures):
    models = defaultdict(dict)
    estimates = defaultdict(dict)
    graph_heads = defaultdict(lambda: defaultdict(dict))
    recipe = {}
    tests = defaultdict(dict)
    pairs = defaultdict(lambda: defaultdict(dict))
    correction_policy = next((fact for fact in facts if fact["field"] == "statistical_evidence/multiple_comparison_policy"), None)
    for fact in facts:
        field = fact["field"]
        node = fact["source"]["node_key"]
        if field.startswith("input_recipe/"):
            recipe[field.removeprefix("input_recipe/")] = fact
        if node.startswith("model:") and fact["source"]["result_ref"] == "model_results:" + node.removeprefix("model:"):
            models[node][field] = fact
            match = re.fullmatch(r"coefficient/(.+)/(estimate|std_error|ci_lower|ci_upper|p_value|log_p_value|p_value_display)", field)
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

    for row in chain(estimates.values(), tests.values(), *(group.values() for group in pairs.values())):
        for key in ("p_value", "p_value_corrected"):
            if key + "_display" in row and key in row:
                row[key] = probability_fact(row, key=key)
    fit_fields = {key: next(iter(heads.values())) for key, heads in graph_heads.items() if len(heads) == 1}
    count_rows = {node: _count_ratio_rows(model, fit_fields.get(node, {}),
                  {term: stats for (owner, term), stats in estimates.items() if owner == node})
                  for node, model in models.items()}
    abstract, change_table, change_owners = _probability_changes(facts, fit_fields)
    for node, model in models.items():
        identity = model.get("model/id", {})
        if (identity.get("source", {}).get("run_id"), identity.get("value")) in change_owners:
            continue
        label = _marker(estimator_fact(model))
        if len(models) > 1:
            label += f" ({_marker(model.get('model/id'))})"
        if count_rows[node]:
            abstract.append(_count_finding(count_rows[node], fit_fields[node]))
        nobs = model.get("model/nobs")
        basis = model.get("inference/nobs_basis", {}).get("value", "rows")
        count_label = {"rows": "observations", "units": "units"}.get(basis)
        if nobs and nobs["value"] is not None:
            count = f"{_marker(nobs)} {count_label}" if count_label else f"sample size {_marker(nobs)}"
            link = " with a log link" if count_rows[node] else ""
            abstract.append(f"The {label} model{link} used {count}.")
        elif model.get("model/model_type"):
            abstract.append(f"The fitted model was {label}.")
        if model.get("model/model_type", {}).get("value") == "logit":
            abstract.append("Coefficients describe the log-odds of the modeled event. The corresponding probability change depends on the starting probability.")
        coefficients = {term: stats for (owner, term), stats in estimates.items() if owner == node}
        source = recipe if (recipe.get("model_id", {}).get("value") == identity.get("value")
                            and recipe.get("model_run_id", {}).get("value") == identity.get("source", {}).get("run_id")) else {}
        operation = source.get("operation", {}).get("value")
        if operation == "subset":
            sentence = (f"The input excluded rows where **{_marker(source['column'])}** equaled "
                        f"**{_marker(source['excluded_value'])}**.")
            r2 = model.get("model/r_squared")
            if r2 and r2["value"] is not None:
                sentence += f" The fitted model had R² {_marker(r2)}."
            abstract.append(sentence)
        if operation == "interaction" and not model.get("model/coefficient_scale_label"):
            left, right, product, outcome = (_marker(source[key]) for key in ("left", "right", "product", "outcome"))
            stats = coefficients.get(source["product"]["value"], {})
            if stats.get("estimate", {}).get("value") is not None:
                sentence = (f"**{product}** is the product of **{left}** and **{right}**. "
                            f"The fitted slope of **{outcome}** with respect to **{left}** changes by "
                            f"{_marker(stats['estimate'])} per one-unit increase in **{right}**")
                if all(stats.get(k, {}).get("value") is not None for k in ("ci_lower", "ci_upper")):
                    sentence += f" (CI {_marker(stats['ci_lower'])} to {_marker(stats['ci_upper'])})"
                if stats.get("p_value", {}).get("value") is not None:
                    sentence += f", p {_marker(stats['p_value'])}"
                abstract.extend([sentence + ".", "Each main-effect coefficient gives the fitted slope when the other variable equals zero."])
                break
        findings = _linear_associations(model, fit_fields.get(node, {}), coefficients)
        if count_rows[node]:
            abstract.append("This fitted association alone cannot establish causality.")
        elif findings:
            if not any(_plays_focus_role(fit_fields.get(node, {}), term) for term in coefficients):
                abstract.append(_focus_sentence(fit_fields.get(node, {})))
            abstract.extend(findings[:2])
        else:
            rows = [(term, stats) for term, stats in coefficients.items()
                    if _effect_term(model, term) and stats.get("estimate", {}).get("value") is not None]
            focused = [row for row in rows if _plays_focus_role(fit_fields.get(node, {}), row[0])]
            if focused:
                rows = focused + [row for row in rows if row not in focused]
            elif rows:
                abstract.append(_focus_sentence(fit_fields.get(node, {})))
                rows = [row for row in rows if not categorical_level(row[0])]
            design = _registered_design(fit_fields.get(node, {}))
            effects = (logit_main_effects(coefficients, design[1]) if design and
                       model.get("model/model_type", {}).get("value") == "logit" else {})
            short_ols = model.get("model/model_type", {}).get("value") in {"ols", "ols_robust"} and len(rows) == 3
            for term, stats in (rows if short_ols else rows[:2]):
                role = _role(model, term)
                estimate = _marker(stats["estimate"])
                term_label = _estimate_label(model, term)
                scale = model.get("model/coefficient_scale_label")
                sentence = f"The fitted coefficient for **{term_label}** was {estimate}"
                column, level = effects.get(term, (None, None))
                if role in ("aggregate", "treatment_contrast"):
                    target = term_label if role == "aggregate" else "treatment contrast"
                    sentence = f"The estimated {target} was {estimate}"
                elif level is not None:
                    sentence = (f"With the other predictors held fixed, the estimated log-odds difference for "
                                f"**{column} = {level}** versus the fitted reference category was {_marker(stats['estimate'])}")
                elif column is not None:
                    sentence = (f"With the other predictors held fixed, the estimated change in log-odds "
                                f"per additional unit of **{column}** was {_marker(stats['estimate'])}")
                elif scale:
                    sentence = f"The coefficient for **{term_label}** on the {_marker(scale)} scale was {estimate}"
                if all(stats.get(key, {}).get("value") is not None for key in ("ci_lower", "ci_upper")):
                    sentence += f" (CI {_marker(stats['ci_lower'])} to {_marker(stats['ci_upper'])})"
                if stats.get("p_value", {}).get("value") is not None:
                    sentence += f", p {_marker(stats['p_value'])}"
                abstract.append(sentence + ".")
        if abstract and not change_table:
            break
    if not abstract and tests:
        for test in list(tests.values())[:2]:
            shown = (("p_value_corrected", "adjusted p") if test.get("p_value_corrected", {}).get("value") is not None
                     else ("p_value", "p"))
            details = [f"{label} {_marker(test[key])}" for key, label in (("statistic", "statistic"), shown)
                       if test.get(key, {}).get("value") is not None]
            abstract.append(f"The registered {_marker(test.get('test_type'))} result" +
                            (f" gives {', '.join(details)}." if details else " is reported below."))
    if not abstract:
        abstract.append("No fitted model or registered statistical test is available to summarize.")
    lines = ["## Abstract", "", *abstract, "", "## Research question and design", "",
             "Author to supply the research question, target population, data source and sampling design.", ""]
    for node, fields in models.items():
        formula = fields.get("inference/formula") or fields.get("inference/fixed_effects_formula")
        has_intercept = any(owner == node and (_role(fields, term) == "intercept" if _role(fields, term)
                                               else term in {"Intercept", "const"}) for owner, term in estimates)
        specification = formula and _specification_sentence(fields.get("model/id"), formula, has_intercept)
        if specification:
            lines += [specification, ""]
            continue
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
    summary_facts = [fact for fact in facts if not fact["field"].startswith("coefficient/")]
    model_sections = re.sub(r"(?m)^(#{2,3}) ", r"#\1 ", draft_text(summary_facts, limitations).strip())
    lines += ["## Results", "", *change_table, model_sections, "", *_honest_did_section(facts, models)]
    if estimates:
        for node, model in models.items():
            level = model.get("inference/confidence_level")
            if level and level["value"] is not None:
                lines += [f"Recorded confidence level for {_marker(model.get('model/id'))}: {_marker(level)}.", ""]
        has_counts = any(count_rows.values())
        only_counts = has_counts and all(count_rows.values())
        show_model = not only_counts or len(models) > 1
        columns = (["Term", "Log-count coefficient", "SE", "95% CI", "p"] if only_counts else
                   ["Term", "Estimate", "SE", "CI lower", "CI upper", "Test"])
        if show_model:
            columns.insert(0, "Model")
        if has_counts:
            columns.append("Expected count ratio for one unit (IRR and 95% CI)")
        has_percentages = any(all(values[3:]) for rows in count_rows.values() for values in rows.values())
        if has_percentages:
            columns.append("Relative change for one unit (% and 95% CI)")
        lines += ["### Estimates", "", _row(columns), _row(["---"] * len(columns))]
        rows = estimates.items()
        if only_counts:
            rows = sorted(rows, key=lambda item: item[0][1] == "Intercept")
        for (node, term), stats in rows:
            estimate, error, low, high = [_marker(stats.get(key)) for key in ("estimate", "std_error", "ci_lower", "ci_upper")]
            p_value = _marker(stats.get("p_value"))
            label = _estimate_label(models[node], term)
            if only_counts:
                row = [label, estimate, error, f"{low} to {high}", p_value]
            else:
                row = [label, estimate, error, low, high, "p " + p_value if p_value != "—" else p_value]
            if show_model:
                name = estimator_fact(models[node], "model/id") if len(models) == 1 else models[node].get("model/id")
                row.insert(0, _marker(name))
            if has_counts:
                ratio = count_rows[node].get(term)
                row.append(f"{_marker(ratio[0])} ({_marker(ratio[1])} to {_marker(ratio[2])}"
                           f"{_count_interval_note(ratio[1], ratio[2])})" if ratio else "—")
                if has_percentages:
                    row.append(f"{_marker(ratio[3])}% ({_marker(ratio[4])}% to {_marker(ratio[5])}%)"
                               if ratio and all(ratio[3:]) else "—")
            lines.append(_row(row))
        lines.append("")
    if tests:
        lines += ["### Registered statistical tests", "",
                  "Each row describes a test of the stated comparison. Effect sizes use the measure recorded for that test.", ""]
        if correction_policy and any(test.get("p_value_corrected", {}).get("value") is not None for test in tests.values()):
            lines += [f"Adjusted p: {_marker(correction_policy)}", ""]
        columns = {"test_id": "Comparison", "test_type": "Test", "statistic": "Statistic", "p_value": "p",
                   "p_value_corrected": "Adjusted p",
                   "effect_size/effect_size_name": "Effect measure", "effect_size/value": "Estimated effect",
                   "effect_size": "Effect size"}
        records = [tests[index] for index in sorted(tests)]
        assumptions = [[fact for field, fact in record.items() if re.fullmatch(r"assumptions/\d+", field)
                        and isinstance(fact["value"], str) and fact["value"].strip()] for record in records]
        common = set.intersection(*[{f["value"] for f in group} for group in assumptions]) if len(records) > 1 else set()
        sources = [[f for f in group if f["value"] in common] for group in assumptions] if common else []
        if sources:
            shared = {f["value"]: f for f in sources[0]}
            label = "a shared assumption" if len(shared) == 1 else "shared assumptions"
            lines += ["Every test in this table records " + ", ".join(_marker(fact) for fact in shared.values())
                      + f" as {label}.", ""]
        lines.extend(_table(columns, records, assumption_sources=sources))
        for idx, result in sorted(tests.items()):
            for field, fact in result.items():
                if re.fullmatch(r"assumptions/\d+", field) and isinstance(fact["value"], str) and fact["value"] in common:
                    continue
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
