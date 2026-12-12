"""Validate saved report choices before projecting older receipts."""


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
