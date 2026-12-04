"""Copyable report selections from a delivery check's verified model companions."""


def report_source_options(check):
    options = []
    for fit in check.get("effect_fit_candidates") or ():
        if not isinstance(fit, dict):
            continue
        model, diagnostic = fit.get("model"), fit.get("diagnostic")
        if (not isinstance(model, dict) or not isinstance(diagnostic, dict)
                or diagnostic.get("run_id") != model.get("run_id")
                or not all(isinstance(value, str) and value for value in (
                    diagnostic.get("artifact_id"), diagnostic.get("sha256"), diagnostic.get("run_id"),
                    fit.get("step_id"), fit.get("method")))):
            continue
        options.append({"step_id": fit["step_id"], "method": fit["method"],
                        "result_ref": {"run_id": diagnostic["run_id"], "artifact_id": diagnostic["artifact_id"],
                                       "role": "diagnostic"}})
    if not options:
        return None
    result = {"operation_id": "report.compose", "parameter": "spec.result_refs", "options": options[:8]}
    if len(options) > 8:
        result.update(omitted=len(options) - 8, read_all_with="inspect_analysis_completion")
    return result


def projected_report_source_options(selection):
    if (not isinstance(selection, dict) or selection.get("operation_id") != "report.compose"
            or selection.get("parameter") != "spec.result_refs"):
        return None
    options = selection.get("options")
    if not isinstance(options, list) or not 1 <= len(options) <= 8:
        return None
    for item in options:
        if not isinstance(item, dict) or set(item) != {"step_id", "method", "result_ref"}:
            return None
        ref = item["result_ref"]
        if (not isinstance(ref, dict) or set(ref) != {"run_id", "artifact_id", "role"}
                or ref["role"] != "diagnostic" or any(not isinstance(v, str) or not 0 < len(v) <= 200
                     for v in (item["step_id"], item["method"], ref["run_id"], ref["artifact_id"]))):
            return None
    result = {k: selection[k] for k in ("operation_id", "parameter", "options")}
    if type(selection.get("omitted")) is int and selection["omitted"] > 0:
        result.update(omitted=selection["omitted"], read_all_with="inspect_analysis_completion")
    return result
