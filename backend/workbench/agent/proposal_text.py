"""A proposal as sentences a person can check before confirming.

"Keep rows where age (年龄) is between 25 and 55" says what will happen;
``{"filters": [{"column": "age", "op": "between", "value": [25, 55]}]}`` makes
the reader do the translation. Every line here is derived from the proposal's
persisted content -- data steps through their registry declaration's
``describe`` -- so it can never say something the proposal does not do. The
raw parameters remain available next to it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from ..services.operation_presentation import bounded_audit_content, operation_title
from typing import Any

Labels = Mapping[str, str]
_EXPERIMENTAL_FAST_NOTICE = " · Experimental fast IV; resource acceptance pending"


def _name(column: Any, labels: Labels) -> str:
    column = str(column)
    label = labels.get(column)
    return f"{column} ({label})" if label and label != column else column


def _names(columns: Sequence[Any], labels: Labels) -> str:
    return ", ".join(_name(column, labels) for column in columns)


_EXPLORE_WORDS = {
    "summarize": "Summary statistics of",
    "summarize_detail": "Detailed summary (percentiles) of",
    "tabulate": "Frequency table of",
    "misstable": "Missing-value pattern of",
    "correlate": "Correlations among",
    "codebook": "Codebook of",
}


_EXPLORE_ZH = {"summarize": "汇总统计", "summarize_detail": "详细统计及分位数", "tabulate": "频数表",
               "misstable": "缺失情况", "correlate": "相关性", "codebook": "变量字典"}


def _explore(spec: Mapping[str, Any], labels: Labels, zh: bool) -> str:
    operation = str(spec.get("operation") or "explore")
    head = _EXPLORE_WORDS.get(operation, f"{operation.replace('_', ' ').capitalize()} of")
    if zh:
        head = _EXPLORE_ZH.get(operation, operation)
    text = f"{head} {_names(spec.get('selected_columns') or (), labels)}"
    options = spec.get("options") or {}
    group = options.get("group_by")
    if group:
        text += ("，分组变量 " if zh else ", by ") + _name(group, labels)
    weight = options.get("frequency_weight")
    if weight:
        text += ("，频数权重 " if zh else ", frequency weighted by ") + _name(weight, labels)
    conditions = [f"{_name(item['column'], labels)} {item['operator']} {item['value']!r}"
                  for item in spec.get("filters") or ()
                  if isinstance(item, Mapping) and {"column", "operator", "value"} <= item.keys()]
    if conditions:
        text += ("，筛选条件 " + " 且 ".join(conditions) if zh else " where " + " and ".join(conditions))
    return text


def _genesis(spec: Mapping[str, Any], labels: Labels, zh: bool) -> str:
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    family = str(spec.get("model_family") or "model")
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    family = family.upper() if family == "ols" else family
    branches = []
    for branch in spec.get("branches") or ():
        if not isinstance(branch, Mapping):
            continue
        predictors = list(branch.get("predictors") or ()) + [f"C({item})" for item in branch.get("categorical") or ()]
        outcome = _name(branch.get("outcome"), labels)
        branches.append(outcome + (" 的解释变量为 " if zh else " on ") + _names(predictors, labels) if predictors else outcome)
    covariance = spec.get("covariance")
    text = f"Estimate {family}: " + "; ".join(branches) if branches else f"Estimate {family} model"
    if zh:
        text = f"估计 {family} 模型" + (" " + "，".join(branches) if branches else "")
    design = []
    for field in contract.column_spec_fields if contract else ():
        value = spec.get(field)
        columns = [value] if isinstance(value, str) else value
        if isinstance(columns, (list, tuple)) and columns:
            role = field.removesuffix("_col").replace("_", " ")
            if zh:
                role = {"entity": "个体", "time": "时间", "cluster": "聚类", "treatment": "处理",
                        "weight": "权重", "instruments": "工具变量", "cohort": "队列"}.get(role, field)
            design.append(f"{role}: {_names(columns, labels)}")
    if design:
        text += " (" + ", ".join(design) + ")"
    if zh:
        return (text + (f"（标准误类型 {covariance}）" if covariance else "")
                + (" · 实验性快速 IV，尚未通过资源验收" if spec.get("estimation_engine") == "fast" else ""))
    return (text + (f" ({covariance} standard errors)" if covariance else "")
            + (_EXPERIMENTAL_FAST_NOTICE if spec.get("estimation_engine") == "fast" else ""))


def _derived_columns(operation_id: str, spec: Mapping[str, Any], labels: Labels, zh: bool) -> str | None:
    """Each new column with the formula that fills it."""
    from ..predictive_research.feature_recipe import feature_recipe_formula

    if operation_id == "data.feature_recipe":
        recipes = [(spec.get("output"), spec.get("recipe_operation_id"), spec.get("inputs"), spec.get("parameters"))]
    else:
        recipes = []
        for item in spec.get("recipes") or ():
            inputs = item.get("input_columns") or ()
            logarithm = item.get("operator") == "natural_log" and len(inputs) == 1
            recipes.append((item.get("output_name"), "log" if logarithm else "derived_variable", inputs,
                            {"input": inputs[0]} if logarithm else {"operator": item.get("operator")}))
    parts = []
    for output, recipe, inputs, parameters in recipes:
        formula = feature_recipe_formula(str(recipe), inputs or (), parameters or {}, name=lambda item: _name(item, labels), zh=zh)
        if formula is None:
            return None
        parts.append(f"{output} = {formula}")
    return ("新建 " if zh else "Create ") + "; ".join(parts) if parts else None


def _design(operation_id: str, spec: Mapping[str, Any], labels: Labels, zh: bool) -> str | None:
    """A pack operation by the name the interface gives it, with the role of every column and its settings."""
    from ..contracts.pack_families import P7_FAMILY_DECLARATIONS

    title = operation_title(operation_id)
    if title is None or not any(operation_id in family.operation_ids for family in P7_FAMILY_DECLARATIONS):
        return None
    parts = []
    for role, columns in (spec.get("column_bindings") or {}).items():
        columns = [columns] if isinstance(columns, str) else columns
        if columns:
            parts.append(f"{role.replace('_', ' ')} = {_names(columns, labels)}")
    for option, value in (spec.get("options") or {}).items():
        word = option.removesuffix("_column").replace("_", " ")
        if isinstance(value, (list, tuple)) and value and not any(isinstance(item, (dict, list)) for item in value):
            shown = ", ".join(map(str, value)) if len(value) <= 6 else f"{value[0]}, …, {value[-1]} ({len(value)})"
            parts.append(f"{word} = {shown}")
        elif isinstance(value, (str, int, float)) and not option.endswith("_policy"):
            parts.append(f"{word} = {_name(value, labels)}")
    return title + (("：" if zh else ": ") + "; ".join(parts) if parts else "")


def step_sentence(operation_id: str, spec: Mapping[str, Any], labels: Labels | None = None, *, zh=False) -> str:
    labels = labels or {}
    if operation_id.startswith("data."):
        from ..data_operation_registry import get_data_operation

        declaration = get_data_operation(operation_id)
        if declaration is not None:
            return declaration.sentence(spec, labels, zh=zh)
    if operation_id in {"data.feature_recipe", "statistical.derive_numeric"}:
        try:
            sentence = _derived_columns(operation_id, spec, labels, zh)
        except Exception:  # noqa: BLE001 - a description must never break a proposal
            sentence = None
        if sentence is not None:
            return sentence
    if operation_id == "statistical.explore":
        return _explore(spec, labels, zh)
    if operation_id == "model.genesis":
        return _genesis(spec, labels, zh)
    if operation_id == "model.custom" and spec.get("capability_ref"):
        return f"{'运行' if zh else 'Run'} {spec['capability_ref']} ({spec.get('operation')})"
    if not zh and operation_id == "model.joint_f_test":
        return f"Joint F-test of the selected terms in model {spec.get('branch_id')}"
    if not zh and operation_id == "model.quadratic_stationary_point":
        return f"Turning point of {_name(spec.get('column'), labels)} in model {spec.get('branch_id')}"
    if not zh and operation_id == "model.white_test":
        return f"White test for heteroskedasticity in model {spec.get('branch_id')}"
    try:
        design = _design(operation_id, spec, labels, zh)
    except Exception:  # noqa: BLE001 - a description must never break a proposal
        design = None
    if design is not None:
        return design
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS, _spec_columns

    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    head = (contract.summary if contract is not None else operation_id).split(". ")[0].rstrip(".")
    if operation_id.startswith(("data.", "model.", "statistical.derive_numeric")):
        head = operation_title(operation_id) or head
    try:
        columns = sorted(_spec_columns(operation_id, spec))
    except Exception:  # noqa: BLE001 - a description must never break a proposal
        columns = []
    if zh:
        head = _zh_action(operation_id, spec)
    return f"{head}: {_names(columns, labels)}" if columns else head


def _metadata(changes: Mapping[str, Any], labels: Labels, zh: bool) -> list[str]:
    patch = changes.get("labels") if isinstance(changes.get("labels"), Mapping) else changes
    words = {
        "variable_labels": "变量标签" if zh else "label",
        "value_labels": "值标签" if zh else "value labels",
        "measurement_level": "测量尺度" if zh else "measurement level",
        "user_missing_values": "缺失值编码" if zh else "missing-value codes",
    }
    lines = []
    for field, word in words.items():
        entries = patch.get(field) if isinstance(patch, Mapping) else None
        if not isinstance(entries, Mapping):
            continue
        for column, value in entries.items():
            name = _name(column, labels)
            if zh:
                lines.append(f"移除 {name} 的{word}" if value is None else f"将 {name} 的{word}设为 {value}")
            else:
                lines.append(f"Remove the {word} of {name}" if value is None else f"Set the {word} of {name} to {value}")
    return lines


def _zh_action(operation_id, fields):
    name = {"graph.fork": "从此节点创建分支，暂不执行", "code.execute": "在数据副本上运行代码",
            "metadata.edit": "更新变量信息", "model.rerun": "重新估计模型", "model.genesis": "估计模型",
            "model.white_test": "White 异方差检验", "model.joint_f_test": "联合 F 检验",
            "model.quadratic_stationary_point": "估计二次项转折点"}.get(
                operation_id, f"执行 {operation_title(operation_id) or operation_id}")
    if fields.get("estimation_engine") == "fast":
        name += " · 实验性快速 IV，尚未通过资源验收"
    details = [str(fields[key]) for key in ("model_type", "branch_id", "column", "target_dtype")
               if isinstance(fields.get(key), str)]
    return "，".join([name, *details, "请核对提案卡片中的参数"])


def proposal_lines(proposal: Mapping[str, Any], labels: Labels | None = None, *, language="en") -> list[str]:
    """One sentence per thing the proposal will do, in order."""

    labels = labels or {}
    operation_id = str(proposal.get("operation_id") or "")
    changes = proposal.get("changes") if isinstance(proposal.get("changes"), Mapping) else {}
    steps = changes.get("steps")
    if isinstance(steps, list) and steps:
        return [
            step_sentence(str(step.get("operation_id") or ""), step.get("spec") or {}, labels, zh=language == "zh")
            for step in steps
            if isinstance(step, Mapping)
        ]
    zh = language == "zh"
    if operation_id == "metadata.edit":
        return _metadata(changes, labels, zh) or ["更新变量信息" if zh else "Edit variable metadata"]
    if operation_id in {"data.column.cast", "data.columns.cast"}:
        casts = changes.get("casts") or [changes]
        return [
            f"将 {_name(item.get('column'), labels)} 的类型改为 {item.get('target_dtype')}" if zh
            else f"Change the type of {_name(item.get('column'), labels)} to {item.get('target_dtype')}"
            for item in casts if isinstance(item, Mapping)
        ]
    if operation_id == "model.rerun":
        source = (proposal.get("target") or {}).get("node_ref") or ("所选节点" if zh else "the selected node")
        parts = [f"从 {source} 重新估计模型" if zh else f"Re-estimate from {source}"]
        if isinstance(changes.get("labels"), Mapping):
            parts += _metadata(changes, labels, zh)
        for key, value in changes.items():
            if key == "labels":
                continue
            if isinstance(value, Mapping) and "new" in value:
                parts.append(f"将 {key} 从 {value.get('old')} 改为 {value['new']}" if zh
                             else f"Change {key} from {value.get('old')} to {value['new']}")
            else:
                parts.append(f"将 {key} 设为 {value}" if zh else f"Set {key} to {value}")
        return parts
    if zh:
        params = changes.get("model_params")
        return [_zh_action(operation_id, params if isinstance(params, Mapping) else changes)]
    if operation_id == "graph.fork":
        return ["Create a new branch of the analysis from this node (runs nothing yet)"]
    if operation_id == "code.execute":
        return ["Run the proposed code on a copy of the data"]
    if operation_id == "model.genesis":
        model_params = changes.get("model_params")
        if (proposal.get("preconditions") or {}).get("genesis_draft") and isinstance(model_params, Mapping):
            return ["Fit the selected uploaded draft: " + str(model_params.get("model_type")),
                    *(f"{key}: {value}" for key, value in model_params.items() if key != "model_type")]
        if isinstance(model_params, Mapping) and model_params.get("estimation_engine") == "fast":
            return [operation_id + _EXPERIMENTAL_FAST_NOTICE]
    return [operation_id or "operation"]
