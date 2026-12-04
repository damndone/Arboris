"""Check individually requested outputs of a new fit against its approved scientific producers."""
from itertools import combinations
from math import sqrt
import re



_FIT = re.compile(
    r"^(?:(?:please|also|and|then|can you|could you|I (?:need|want) you to)\s+)*"
    r"(?:estimate|fit|regress|run (?:a|the) regression)\b"
    r"|^(?:请|并|再|重新|同时|帮我|另外)*(?:(?:用|使用)[^，。；]{1,36})?(?:拟合|估计)(?!值|量)", re.I)
_OUTPUT = {
    "interval": re.compile(r"\bconfidence intervals?\b|\b(?:95%\s*)?CIs?\b|置信区间", re.I),
    "diagnostics": re.compile(r"\bdiagnostics?\b|诊断", re.I),
    "robustness": re.compile(r"\b(?:robustness|sensitivity)\s+(?:checks?|analys[ie]s|tests?|comparisons?)\b|(?:稳健性|敏感性)(?:检验|检查|分析|对照|比较)", re.I),
    "report": re.compile(r"\b(?:(?:a|the|short|brief|written|write|compose|generate)\s+)+report\b|(?:写|生成|撰写|提供|给出|书面|简短)(?:一份|简短的?|书面的?|分析)?报告", re.I),
}
_NEGATED = re.compile(r"(?:do not|don't|without|omit|skip|no|not requesting|不要|不用|无需|跳过|不做|不需要)\s*(?:(?:a|the|any|an|new)\s+)?$", re.I)


def requested_fit_outputs(text, previous=()):
    from .task_requirements import _QUOTED_TEXT

    text = _QUOTED_TEXT.sub(" ", text)
    clauses = re.split(r"[.!?,;。！？，；]|\b(?:and then|then|and (?=(?:also )?(?:fit|estimate)\b))\s+|(?:然后|并请)", text, flags=re.I)
    start = next((i for i, part in enumerate(clauses) if _FIT.match(part.strip())), None)
    extension = previous and re.match(r"^(?:also|additionally|in addition)\b|^(?:另外|此外|同时还|还请|也请)", text.strip(), re.I)
    if start is None and not extension:
        return []
    text = ", ".join(part for part in clauses[start or 0:] if not re.match(
        r"^\s*(?:what (?:is|are)|how (?:does|would|should)|explain|interpret|如何|什么是|解释|解读)", part, re.I))
    outputs = [key for key, pattern in _OUTPUT.items() if any(not _NEGATED.search(text[:m.start()])
            for m in pattern.finditer(text))]
    if not extension and "robustness" not in outputs and not re.search(r"\b(?:fit|regression|regress)\b|拟合|回归", text, re.I):
        return []
    if "interval" in outputs:
        levels = re.findall(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*%\s*(?:confidence intervals?|CI\b|置信区间)", text, re.I)
        if levels:
            outputs.remove("interval")
            outputs.extend("interval@" + value for value in dict.fromkeys(levels))
    return sorted(set(outputs).union(previous if extension else ()))


def _fits(operations):
    return [(branch["outcome"], tuple(branch["predictors"]), spec.get("source"), branch)
            for op in operations if op["operation_id"] == "model.genesis"
            for spec in [op["spec"]] for branch in spec.get("branches", []) if "outcome" in branch and "predictors" in branch]


def planned_gaps(contract, wanted):
    if not wanted or not contract or contract.get("scope", "analysis") != "question":
        return []
    ops = [d["operation"] for d in contract.get("requirements", [])]
    fits = _fits(ops)
    covered = {"interval", "diagnostics"} if fits else set()
    if any(op["operation_id"] == "report.compose" for op in ops):
        covered.add("report")
    if any(y == y2 and set(x) and set(x2) and (set(x) <= set(x2) or set(x2) <= set(x)) and (set(x) != set(x2) or source != source2 or
           any(branch.get(k) != branch2.get(k) for k in ("polynomials", "categorical")))
           for (y, x, source, branch), (y2, x2, source2, branch2) in combinations(fits, 2)):
        covered.add("robustness")
    return [key for key in wanted if key.partition("@")[0] not in covered]


def _kernel(products, ref, model):
    artifact = products.load({**ref, "artifact_id": "inference_kernel_" + model["model_id"]})
    kernel = (artifact.payload if artifact else None) or {}
    if (kernel.get("model_id") != model["model_id"] or kernel.get("model_type") not in (model.get("model_type"), model.get("model"))
            or kernel.get("nobs") != model.get("nobs") or kernel.get("covariance_estimator") != model.get("covariance_estimator")):
        return {}
    return kernel


def _interval(model, kernel):
    from ..postestimation.core import single_inference
    from .completion import _number

    config = model.get("inference_config") or {}
    level = config.get("confidence_level")
    predictors = model.get("x_columns") or []
    if not predictors or not _number(level) or not 0 < level < 1 or not kernel:
        return False
    try:
        for name in predictors:
            term = model["coefficients"][name]
            position = kernel["vcov_param_names"].index(name)
            coefficient = kernel["params"][kernel["param_names"].index(name)]
            error = sqrt(kernel["vcov"][position][position])
            if (coefficient != term["estimate"] or error != term["std_error"] or not error
                    or single_inference(kernel, coefficient, error, level)["ci"] != [term["ci_lower"], term["ci_upper"]]):
                return False
    except (KeyError, IndexError, TypeError, ValueError):
        return False
    return True


def _changed_design(left, right):
    from .completion import _different_estimation, _number

    _, a, ka = left
    _, b, kb = right
    if (not a.get("y_column") or a["y_column"] != b.get("y_column") or a.get("model_type") != b.get("model_type")
            or not _different_estimation(a, b) or not ka or not kb):
        return False
    x, y = set(a.get("x_columns") or []), set(b.get("x_columns") or [])
    if not x or not y or not (x <= y or y <= x):
        return False
    samples = [v.get("analysis_sample_fingerprint") for v in (a, b)]
    if not all(samples):
        return False
    if samples[0] != samples[1]:
        return x == y and a["nobs"] != b["nobs"]
    return (x != y and ka.get("df_method") == kb.get("df_method") == "residual"
            and _number(ka.get("df_resid")) and _number(kb.get("df_resid"))
            and (ka["df_resid"] > kb["df_resid"] if x < y else kb["df_resid"] > ka["df_resid"]))


def observed_gaps(plan, checked, products, wanted, *, reader=None):
    from ..artifacts import registered_artifacts_at
    from .completion import PLAYBOOKS, _diagnostics, playbook_types, report_missing_sources
    from .plan_criteria import _source

    contract = plan.completion
    if not wanted or not contract or contract.get("scope", "analysis") != "question":
        return []
    verified = {row["id"]: row["verified_artifacts"] for row in checked["requirements"] if row["status"] == "verified"}
    models, reports, covered = [], [], set()
    for d in contract.get("requirements", []):
        operation = d["operation"]["operation_id"]
        for ref in verified.get(d["id"], []):
            artifact = products.load(ref)
            if operation == "report.compose" and artifact and artifact.artifact_type == "report":
                reports.append(ref)
            if operation == "model.genesis" and (m := products.model(ref, artifact)):
                models.append((ref, m, _kernel(products, ref, m)))
    selected = {(ref["run_id"], ref["artifact_id"]) for ref in (plan.completion_evidence or {}).get("models", [])}
    primary = [row for row in models if not selected or (row[0]["run_id"], row[0]["artifact_id"]) in selected]
    levels = [key for key in wanted if key.partition("@")[0] == "interval"]
    intervals = {(ref["run_id"], ref["artifact_id"]) for ref, m, kernel in models
                 if (levels or reader is not None and "report" in wanted) and _interval(m, kernel)}
    if levels and primary and all((ref["run_id"], ref["artifact_id"]) in intervals for ref, _, _ in primary):
        covered.update(key for key in levels if "@" not in key or all(
            float(key.partition("@")[2]) / 100 == m["inference_config"]["confidence_level"] for _, m, _ in primary))
    diagnostic_values = {}
    for ref, m, _ in primary:
        if "diagnostics" in wanted:
            families = [f for f in PLAYBOOKS if m.get("model_type") in playbook_types(f)]
            entries = registered_artifacts_at(products.runs / ref["run_id"], f"model_results/diagnostics_{m['model_id']}.json")
            for entry in entries:
                candidate = {"run_id": ref["run_id"], "artifact_id": entry["artifact_id"]}
                diagnostic = products.load(candidate)
                value = diagnostic.payload if diagnostic and diagnostic.artifact_type == "model_diagnostic" else None
                if (value and value.get("model_id") == m["model_id"] and _source(products, contract["source"], candidate)
                        and any(_diagnostics(f, [value]) for f in families)):
                    diagnostic_values[(ref["run_id"], ref["artifact_id"])] = value
                    break
    if primary and len(diagnostic_values) == len(primary):
        covered.add("diagnostics")
    primary_ids = {(ref["run_id"], ref["artifact_id"]) for ref, _, _ in primary}
    comparisons = [pair for pair in combinations(models, 2) if _changed_design(*pair) and any(
        (ref["run_id"], ref["artifact_id"]) in primary_ids for ref, _, _ in pair)]
    if comparisons:
        covered.add("robustness")
    selections = comparisons if "robustness" in wanted else [tuple(primary)] if primary else []
    if any(not report_missing_sources(products, report, [m[0] for m in selection])
           for selection in selections for report in reports):
        covered.add("report")
    if (reader is not None and set(wanted) <= covered and "report" in wanted and "report" in covered and len(reports) == 1
            and models and all(d["operation"]["operation_id"] in {"model.genesis", "report.compose"}
                                         for d in contract.get("requirements", []))
            and not report_missing_sources(products, reports[0], [ref for ref, _, _ in models])):
        reader.update(report=reports[0], fits=models, diagnostics=diagnostic_values, intervals=intervals)
    return [key for key in wanted if key not in covered]


def review_gaps(keys, language):
    labels = {"interval": ("confidence interval", "置信区间"), "diagnostics": ("model diagnostics", "模型诊断"),
              "robustness": ("robustness comparison", "稳健性比较"), "report": ("written report", "书面报告")}
    zh = language == "zh"
    return ("此计划尚未说明如何交付：" if zh else "The proposed plan still needs a method for: ") + ", ".join(
        labels[key.partition("@")[0]][int(zh)] + (" (" + key.partition("@")[2] + "%)" if "@" in key else "") for key in keys)


def render_fit_report(reader, language):
    """Use the registered coefficient scale for each specification covered by the report."""
    from ..engine.capabilities import MODEL_UI_META
    from ..services.manual_report_text import format_number, format_p_value
    from .completion import _number
    fits = reader["fits"]
    zh = language == "zh"
    lines = ["已生成报告。下列数值为模型系数。" if zh else "The report is ready. Values below are model coefficients."]
    compact = sum(len(model.get("x_columns") or []) for _, model, _ in fits) > 48
    for ref, model, _ in fits:
        terms = model.get("x_columns") or []
        outcome = model.get("y_column")
        if not outcome or not terms:
            return None
        identity = (ref["run_id"], ref["artifact_id"])
        family = model.get("model_type") or model.get("model")
        method = MODEL_UI_META.get(family, {}).get("label") or MODEL_UI_META.get(model.get("model"), {}).get("label") or family
        heading = ", ".join(str(value) for value in (method, model.get("covariance_estimator")) if value)
        heading = f"{heading} · " if heading else ""
        if compact:
            lines.append(f"{heading}{outcome} (n = {model['nobs']}, {len(terms)} " + ("个预测变量)" if zh else "predictors)"))
        else:
            lines.append(f"{heading}{outcome} ~ {' + '.join(terms)} (n = {model['nobs']})")
            for term in terms:
                row = model["coefficients"].get(term) or {}
                if not _number(row.get("estimate")):
                    return None
                number = f"  {term} = {format_number(row['estimate'])}"
                if identity in reader["intervals"]:
                    level = model["inference_config"]["confidence_level"]
                    number += f" ({100 * level:g}% CI [{format_number(row['ci_lower'])}, {format_number(row['ci_upper'])}])"
                lines.append(number)
        diagnostic = reader["diagnostics"].get(identity) or {}
        bp = diagnostic.get("breusch_pagan") or {}
        if _number(bp.get("lm")) and _number(bp.get("p_value")) and 0 <= bp["p_value"] <= 1:
            probability = format_p_value(bp["p_value"])
            lines.append(f"  Breusch–Pagan LM = {format_number(bp['lm'])}, p "
                         + (probability if probability.startswith("<") else "= " + probability))
        cooks = diagnostic.get("cooks_distance") or {}
        if type(cooks.get("n_high")) is int and _number(cooks.get("threshold")):
            threshold = format_number(cooks["threshold"])
            lines.append((f"  Cook 距离超过 {threshold} 的观测数为 {cooks['n_high']}。" if zh else
                          f"  Cook’s distance exceeded {threshold} for {cooks['n_high']} observations."))
    if compact:
        lines.append("各系数及区间见报告中的回归表。" if zh else "Open the regression table in the report for the coefficient estimates.")
    lines.append("这些估计取决于所列模型规格。因果识别和模型适用性仍需审查。" if zh else
                 "These estimates depend on the listed specifications. Causal identification and model suitability remain unverified.")
    return "\n".join(lines)
