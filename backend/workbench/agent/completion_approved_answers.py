"""Render a complete set of bounded public results from the approved question's receipts."""
from html import escape
import math
import re
from pathlib import Path

from ..api_errors import WorkbenchAPIError
from ..egress import load_policy
from ..services.manual_report_text import format_number
from ..statistical_exploration_spec import ExplorationSpec, exploration_fingerprint
from . import permissions
from .bounds import _bounded_label
from .context_tools_support.summaries_public import _public_operation_artifact_result
from .permission_config import project_permission_rules
from .turn_messages import detect_language


def _label(value):
    if not isinstance(value, str) or not value.strip() or _bounded_label(value) != value or not value.isprintable():
        raise ValueError("unavailable category label")
    return re.sub(r"([\\`*_\[\]|])", r"\\\1", escape(value, quote=False))


def _number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("unavailable result number")
    return format_number(value).replace("-", "−", 1) if value < 0 else format_number(value)


def _counts(product, public, step, state, source, zh):
    spec = ExplorationSpec(**step["spec"])
    data = product.payload
    if (spec.operation != "tabulate" or spec.options or spec.filters or spec.derived_definitions
            or data["spec"] != spec.to_dict() or len(spec.selected_columns) != 1
            or exploration_fingerprint(source["sha256"], spec) != data["fingerprint"]
            or data["fingerprint"] != state["result_fingerprint"]):
        return None
    column, = spec.selected_columns
    rows = public["frequencies"]
    info = public["variables"][column]
    if (not 0 < len(rows) <= 12 or len(data["result"]["rows"]) != len(rows) or info["truncated"]
            or any(row["variable"] != column or type(row["count"]) is not int or row["count"] < 0 for row in rows)):
        return None
    labels = [_label(str(row["value"])) for row in rows if type(row["value"]) in (str, int, float)]
    if len(set(labels)) != len(rows):
        return None
    frequencies = ", ".join(f"{label} {row['count']}" for label, row in zip(labels, rows, strict=True))
    return f"按 {_label(column)} 分组的样本数：{frequencies}。" if zh else f"Sample counts by {_label(column)}: {frequencies}."


def _test_row(row, columns, zh, contrasts):
    test = _label(row["test_type"].replace("_", " "))
    if row.get("warnings") or type(row["nobs"]) is not int or row["nobs"] <= 0 or not 0 <= row["p_value"] <= 1:
        return None
    inference = f"{test}, n = {row['nobs']}, p = {_number(row['p_value'])}"
    if "p_value_corrected" in row:
        if not 0 <= row["p_value_corrected"] <= 1:
            return None
        method = _label(row["correction_method"].replace("_", "-")).upper()
        inference += (f"，{method} 校正 p" if zh else f", {method} adjusted p") + f" = {_number(row['p_value_corrected'])}"
    effect = row.get("effect") or {}
    if "outcome" in row and "group" in row:
        if set(columns) != {row["outcome"], row["group"]}:
            return None
        outcome, grouping = _label(row["outcome"]), _label(row["group"])
        groups = row["groups"]
        if len(groups) == 2 and groups[0] != groups[1]:
            left, right = groups
            for field, difference, label in (("mean", "difference", "均值"), ("median", "median_difference", "中位数")):
                if difference not in effect:
                    continue
                centers = f"{_label(left)} = {_number(effect[field + '_' + left])}, {_label(right)} = {_number(effect[field + '_' + right])}"
                contrasts.append({"outcome": row["outcome"], "group": row["group"], "groups": list(groups),
                                  "center": field, "difference": effect[difference]})
                contrast = f"{_label(right)} − {_label(left)} = {_number(effect[difference])}"
                return (f"{outcome} 按 {grouping} 分组的{label}为 {centers}。{label}差（{outcome} 原始单位）为 {contrast}。{inference}。"
                        if zh else f"{field.title()} {outcome} by {grouping}: {centers}. {field.title()} difference in {outcome} units: {contrast}. {inference}.")
        subject = f"{outcome} ({grouping})"
    elif row.get("variables") == columns:
        subject = ", ".join(_label(column) for column in columns)
    else:
        return None
    statistic = _number(row["statistic"])
    return (f"{subject}：检验统计量 = {statistic}。{inference}。"
            if zh else f"{subject}: test statistic = {statistic}. {inference}.")


def _test_table(public, product, zh, contrasts):
    rows = public["results"]
    if not 0 < len(rows) <= 8 or len(rows) != len(product.payload["result"]["result"]["results"]):
        return None
    lines = [_test_row(row, public["source_columns"], zh, contrasts) for row in rows]
    return "\n".join(lines) if all(lines) else None


def render(root, plan, steps, products, checked):
    try:
        if not 0 < len(steps) <= 8:
            return None
        policy = load_policy(Path(root))
        allowed = policy.allowed_classes(provider_id="", locality="local")
        permit = permissions.decide(permissions.Mode.ASK, permissions.Request(
            "inspect_operation_artifact", permissions.PermissionClass.READ), project_permission_rules(Path(root)))
        if permit.outcome != permissions.Outcome.ALLOW or not {"aggregate", "model_result", "workbench_state"} <= allowed:
            return None
        pins = [ref for row in checked["requirements"] if row["status"] == "verified" for ref in row["verified_artifacts"]]
        pins.extend(ref for row in checked.get("verified_proposal_outputs", []) for ref in row["artifacts"])
        zh = detect_language(plan.question) == "zh"
        lines, contrasts = [], []
        source = plan.completion["source"]
        for item, state, refs in steps:
            ref, = refs
            product = products.load(ref)
            public, _ = _public_operation_artifact_result(product.artifact_type, product.payload)
            if not public or ref["run_id"] != source["run_id"] or any(
                    public["dataset_source"][key] != source[key] for key in ("artifact_id", "sha256")):
                return None
            if product.artifact_type == "statistical_exploration":
                columns = item["spec"]["selected_columns"]
                line = _counts(product, public, item, state, source, zh)
            elif {**ref, "sha256": product.sha256} in pins and product.artifact_type == "workflow_capability_result":
                columns = public["source_columns"]
                line = _test_table(public, product, zh, contrasts)
            else:
                return None
            if not line or any(policy.protected_column(column, locality="remote") for column in columns):
                return None
            lines.append(line)
        return {"approved_result_answer": "\n\n".join(lines), "approved_result_contrasts": contrasts}
    except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError, WorkbenchAPIError):
        return None
