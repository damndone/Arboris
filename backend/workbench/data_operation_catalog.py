"""Declarations of every data operation.

Each operation is declared once -- fields, schemas, the columns it reads and
produces, its validation, its executor, a worked example and a readable
description -- and every surface derives from the declaration: the HTTP
transform route, the Agent's workflow vocabulary and compile checks, and the
proposal summaries people read before confirming (see
``data_operation_registry``).

The executors live in ``data_operations`` beside their helpers; the contract
metadata below was moved here from the Agent's workflow contracts unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

from .contracts.common import closed_object
from .data_operation_registry import DataOperationDeclaration, Labels, register_data_operation

# -- contract metadata (fields, schemas, enums) -------------------------------

def _contract(
    summary: str,
    *,
    fields: Mapping[str, str],
    required: tuple[str, ...],
    schemas: Mapping[str, dict[str, Any]],
    enum_fields: tuple[str, ...] = (),
    natural_language_enabled: bool,
) -> dict[str, Any]:
    if fields.keys() != schemas.keys() or not set(required).issubset(fields):
        raise ValueError("Declare exactly one schema per field and describe every required input.")
    field_types = {}
    for name in fields:
        kind = schemas[name]["type"]
        if isinstance(kind, str):
            field_types[name] = "list" if kind == "array" else kind
    return {
        "summary": summary,
        "fields": fields,
        "required": required,
        "field_types": field_types,
        "field_schemas": schemas,
        "field_enums": {name: tuple(schemas[name]["enum"]) for name in enum_fields},
        "natural_language_enabled": natural_language_enabled,
    }


def _nonempty_string() -> dict[str, Any]:
    return {"type": "string", "minLength": 1}


def _distinct_items(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "minItems": 1, "uniqueItems": True, "items": items}


def _columns() -> dict[str, Any]:
    return _distinct_items(_nonempty_string())


def _row_range() -> dict[str, Any]:
    return closed_object({key: {"type": "integer", "minimum": 0} for key in ("start", "stop")})


def _growth_bounds(policy: str) -> dict[str, Any]:
    factor = {"type": "number", "exclusiveMinimum": 0}
    return {
        policy: {
            "type": "object",
            "properties": {"max_rows": {"type": "integer", "minimum": 0}, "max_growth_factor": factor},
            "additionalProperties": False,
            "minProperties": 1,
        },
        "max_growth_factor": factor.copy(),
    }


_SECONDARY_FIELDS = {
    "secondary_run_id": "Real run id for the secondary dataset, discovered from project evidence.",
    "secondary_node_id": "Real graph node id for the secondary dataset.",
    "secondary_artifact_id": "Real artifact-index id for the secondary dataset.",
}


def _secondary_schemas() -> dict[str, Any]:
    return {key: _nonempty_string() for key in _SECONDARY_FIELDS}


_AGGREGATE_CONTRACT = _contract(
    'Aggregate rows by declared groups and named functions.',
    fields={
        'group_by': 'Group-key columns.',
        'aggregations': 'Named aggregation declarations.',
    },
    required=('group_by', 'aggregations'),
    schemas={
        'group_by': _columns(),
        'aggregations': {
            'type': 'array',
            'minItems': 1,
            'items': closed_object({
                'column': _nonempty_string(),
                'func': {'type': 'string', 'enum': ['sum', 'mean', 'median', 'min', 'max', 'count', 'std']},
                'output': _nonempty_string(),
            }),
        },
    },
    natural_language_enabled=False,
)

_APPEND_CONTRACT = _contract(
    'Append a declared secondary dataset with an explicit schema policy.',
    fields={
        **_SECONDARY_FIELDS,
        'schema_policy': 'Schema policy: exact or union.',
        'row_growth_policy': 'Explicit row-growth bound.',
        'max_growth_factor': 'Legacy growth-factor bound.',
    },
    required=tuple(_SECONDARY_FIELDS),
    schemas={
        **_secondary_schemas(),
        'schema_policy': {'type': 'string', 'enum': ['exact', 'union']},
        **_growth_bounds('row_growth_policy'),
    },
    enum_fields=('schema_policy',),
    natural_language_enabled=True,
)

_DEDUPE_CONTRACT = _contract(
    'Remove duplicate rows using an explicit key and keep policy.',
    fields={
        'columns': 'Deduplication key columns.',
        'keep': 'first or last occurrence.',
    },
    required=('columns', 'keep'),
    schemas={
        'columns': _columns(),
        'keep': {'type': 'string', 'enum': ['first', 'last']},
    },
    natural_language_enabled=False,
)

_FILL_MISSING_CONTRACT = _contract(
    'Resolve missing values with an explicit per-column strategy.',
    fields={
        'strategies': 'Per-column drop, constant, mean, median, or mode strategies.',
        'group_by': 'Optional grouping columns for within-group mean, median or mode. No pooled fallback.',
    },
    required=('strategies',),
    schemas={
        'group_by': _columns(),
        'strategies': {
            'type': 'array',
            'minItems': 1,
            'items': closed_object({
                'column': _nonempty_string(),
                'strategy': {'type': 'string', 'enum': ['drop_rows', 'constant', 'mean', 'median', 'mode']},
                'value': {},
            }, required=['column', 'strategy']),
        },
    },
    natural_language_enabled=False,
)

_LAG_CONTRACT = _contract(
    'Create deterministic lag columns from an ordered dataset.',
    fields={
        'columns': 'Columns to lag.',
        'lags': 'Positive integer lag periods.',
        'difference': 'Optional non-negative difference order before lagging.',
    },
    required=('columns', 'lags'),
    schemas={
        'columns': _columns(),
        'lags': _distinct_items({'type': 'integer', 'minimum': 1}),
        'difference': {'type': 'integer', 'minimum': 0},
    },
    natural_language_enabled=False,
)

_MERGE_CONTRACT = _contract(
    'Merge the current dataset with a declared secondary dataset.',
    fields={
        **_SECONDARY_FIELDS,
        'keys': 'Non-empty join-key column list present in both datasets.',
        'how': 'Join mode: left, right, inner, or outer.',
        'indicator': 'Optional true or a non-empty output-column name.',
        'growth_policy': 'Explicit row-growth bound.',
        'max_growth_factor': 'Legacy growth-factor bound.',
    },
    required=(*_SECONDARY_FIELDS, "keys"),
    schemas={
        **_secondary_schemas(),
        'keys': _columns(),
        'how': {'type': 'string', 'enum': ['left', 'right', 'inner', 'outer']},
        'indicator': {'type': ['boolean', 'string'], 'minLength': 1},
        **_growth_bounds('growth_policy'),
    },
    enum_fields=('how',),
    natural_language_enabled=True,
)

_RENAME_CONTRACT = _contract(
    'Rename existing columns with collision-checked mapping.',
    fields={
        'mapping': 'Non-empty old-column to new-column mapping.',
    },
    required=('mapping',),
    schemas={
        'mapping': {
            'type': 'object',
            'minProperties': 1,
            'additionalProperties': _nonempty_string(),
        },
    },
    natural_language_enabled=False,
)

_RESHAPE_CONTRACT = _contract(
    'Reshape the current dataset with an explicitly declared direction.',
    fields={
        'direction': 'Direction: wide_to_long or long_to_wide.',
        'id_columns': 'Identifier columns for wide_to_long.',
        'value_columns': 'Measured wide columns for wide_to_long.',
        'index': 'Index columns for long_to_wide.',
        'columns': 'Long-form column containing wide labels.',
        'values': 'Long-form value column.',
        'var_name': 'Output variable-name column for wide_to_long.',
        'value_name': 'Output value column for wide_to_long.',
    },
    required=('direction',),
    schemas={
        'direction': {'type': 'string', 'enum': ['wide_to_long', 'long_to_wide']},
        'id_columns': _columns(),
        'value_columns': _columns(),
        'index': _columns(),
        'columns': _nonempty_string(),
        'values': _nonempty_string(),
        'var_name': _nonempty_string(),
        'value_name': _nonempty_string(),
    },
    enum_fields=('direction',),
    natural_language_enabled=True,
)

_SUBSET_CONTRACT = _contract(
    'Subset rows and columns with closed comparison operators.',
    fields={
        'columns': 'Output columns, in this order; omitted keeps every column of the input table.',
        'filters': 'ANDed closed filters with column, op, and operator value.',
        'equals': 'Legacy equality map retained for compatibility.',
        'row_indices': 'Explicit zero-based row indices.',
        'exclude_row_indices': 'Zero-based row indices to leave out; every other row is kept.',
        'row_index_range': 'Bounded half-open row range.',
        'row_range': 'Legacy alias for row_index_range.',
    },
    required=(),
    schemas={
        'columns': _columns(),
        'filters': {
            'type': 'array',
            'items': closed_object({
                'column': _nonempty_string(),
                'op': {
                    'type': 'string',
                    'enum': [
                        'eq', 'ne', 'gt', 'ge', 'lt', 'le', 'in', 'not_in', 'between', 'is_missing',
                        'not_missing',
                    ],
                },
                'value': {},
            }, required=['column', 'op']),
        },
        'equals': {'type': 'object', 'additionalProperties': {}},
        'row_indices': _distinct_items({'type': 'integer', 'minimum': 0}),
        'exclude_row_indices': _distinct_items({'type': 'integer', 'minimum': 0}),
        'row_index_range': _row_range(),
        'row_range': _row_range(),
    },
    natural_language_enabled=True,
)

_TSSET_CONTRACT = _contract(
    'Declare and stably order a time or panel-time index.',
    fields={
        'time_column': 'Time column.',
        'frequency': 'Declared frequency: D, W, M, Q, or Y.',
        'panel_id_column': 'Optional panel identifier column.',
    },
    required=('time_column', 'frequency'),
    schemas={
        'time_column': _nonempty_string(),
        'frequency': {'type': 'string', 'enum': ['D', 'W', 'M', 'Q', 'Y']},
        'panel_id_column': _nonempty_string(),
    },
    enum_fields=('frequency',),
    natural_language_enabled=False,
)

_ROW_INDEX_CONTRACT = _contract(
    "Add a column holding each row's position in the dataset's current order (1, 2, ..., n). When the "
    'rows are already in time order and the data has no time column, use it as the time column of a '
    'time-series operation, and say in the answer that row order was taken as time.',
    fields={
        'output': 'Name of the new position column; must not exist yet.',
        'start': 'Optional integer position of the first row (default 1).',
    },
    required=('output',),
    schemas={
        'output': _nonempty_string(),
        'start': {'type': 'integer'},
    },
    natural_language_enabled=True,
)


# -- readable descriptions ----------------------------------------------------


def _name(column: Any, labels: Labels) -> str:
    column = str(column)
    label = labels.get(column)
    return f"{column} ({label})" if label and label != column else column


def _names(columns: Sequence[Any], labels: Labels) -> str:
    return ", ".join(_name(column, labels) for column in columns)


def _value(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(value) if isinstance(value, str) else str(value)


_FILTER_WORDS = {
    "eq": "=", "ne": "≠", "gt": ">", "ge": "≥", "lt": "<", "le": "≤",
}


def _filter(item: Mapping[str, Any], labels: Labels, zh: bool) -> str:
    column, op = _name(item["column"], labels), item["op"]
    value = item.get("value")
    if op in _FILTER_WORDS:
        return f"{column} {_FILTER_WORDS[op]} {_value(value)}"
    if op == "between":
        if zh:
            return f"{column} 介于 {_value(value[0])} 和 {_value(value[1])} 之间"
        return f"{column} is between {_value(value[0])} and {_value(value[1])}"
    if op in {"in", "not_in"}:
        values = ", ".join(_value(item) for item in value)
        if zh:
            return f"{column} {'不在' if op == 'not_in' else '在'}以下值中（{values}）"
        return f"{column} is {'not ' if op == 'not_in' else ''}one of {values}"
    if zh:
        return f"{column} {'非缺失' if op == 'not_missing' else '缺失'}"
    return f"{column} is {'not ' if op == 'not_missing' else ''}missing"


def _describe_subset(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    conditions = [_filter(item, labels, zh) for item in spec.get("filters") or ()]
    conditions += [f"{_name(column, labels)} = {_value(value)}" for column, value in (spec.get("equals") or {}).items()]
    parts = []
    if conditions:
        parts.append(f"保留满足 {' 且 '.join(conditions)} 的行" if zh else f"Keep rows where {' and '.join(conditions)}")
    span = spec.get("row_index_range") or spec.get("row_range")
    if span is not None:
        start, stop = (span["start"], span["stop"]) if isinstance(span, Mapping) else span
        parts.append(("保留行号范围 " if zh else "Keep row indices ") + f"[{start}, {stop})")
    for field, verb in (("row_indices", "保留行号" if zh else "Keep row indices"),
                        ("exclude_row_indices", "排除行号" if zh else "Exclude row indices")):
        indices = spec.get(field)
        if indices is not None:
            shown = ", ".join(map(str, indices[:10]))
            if len(indices) > 10:
                shown += f"…（共 {len(indices)} 行）" if zh else f"… ({len(indices)} total)"
            parts.append(f"{verb} {shown}")
    if not parts:
        parts.append("保留全部行" if zh else "Keep all rows")
    if spec.get("columns"):
        parts.append(("保留列 " if zh else "columns ") + _names(spec["columns"], labels))
    return ("，" if zh else "; ").join(parts)


def _describe_merge(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    text = (
        f"Merge with {spec.get('secondary_node_id')} of run {spec.get('secondary_run_id')} "
        f"on {_names(spec.get('keys') or (), labels)} ({spec.get('how', 'left')} join)"
    )
    if zh:
        text = (f"按 {_names(spec.get('keys') or (), labels)} 与运行 {spec.get('secondary_run_id')} 的节点 "
                f"{spec.get('secondary_node_id')} 合并（{spec.get('how', 'left')}）")
    if spec.get("indicator") is not None:
        text += ("，来源标记列 " if zh else ", marking each row's source in ") + str(
            "_merge" if spec["indicator"] is True else spec["indicator"])
    return text


def _describe_append(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    policy = spec.get("schema_policy", "exact")
    if zh:
        return (f"追加运行 {spec.get('secondary_run_id')} 的节点 {spec.get('secondary_node_id')} 中的行"
                + ("（列必须完全一致）" if policy == "exact" else "（列取并集，缺少的列填为缺失值）"))
    return (
        f"Append the rows of {spec.get('secondary_node_id')} of run {spec.get('secondary_run_id')} "
        + ("(columns must match exactly)" if policy == "exact" else "(union of columns; absent ones are missing)")
    )


def _describe_reshape(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    if zh:
        if spec.get("direction") == "wide_to_long":
            return (f"宽表转长表，按 {_names(spec.get('id_columns') or (), labels)} 将 "
                    f"{_names(spec.get('value_columns') or (), labels)} 堆叠为 "
                    f"{spec.get('var_name', 'variable')} 和 {spec.get('value_name', 'value')}")
        return (f"长表转宽表，按 {_names(spec.get('index') or (), labels)} 分行，"
                f"按 {_name(spec.get('columns'), labels)} 分列，填入 {_name(spec.get('values'), labels)}")
    if spec.get("direction") == "wide_to_long":
        return (
            f"Reshape wide to long: stack {_names(spec.get('value_columns') or (), labels)} into "
            f"{spec.get('var_name', 'variable')} / {spec.get('value_name', 'value')}, "
            f"one row per {_names(spec.get('id_columns') or (), labels)} and column"
        )
    return (
        f"Reshape long to wide: one column per value of {_name(spec.get('columns'), labels)}, "
        f"holding {_name(spec.get('values'), labels)}, one row per {_names(spec.get('index') or (), labels)}"
    )


def _describe_dedupe(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    if zh:
        keep = {"first": "第一条", "last": "最后一条"}.get(spec.get("keep"), spec.get("keep"))
        return f"按 {_names(spec.get('columns') or (), labels)} 去重，保留{keep}"
    return f"Drop rows that repeat {_names(spec.get('columns') or (), labels)}, keeping the {spec.get('keep')} one"


def _describe_rename(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    return ("重命名 " if zh else "Rename ") + ", ".join(f"{_name(old, labels)} → {new}" for old, new in (spec.get("mapping") or {}).items())


def _describe_aggregate(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    parts = [
        f"{item['func']}({_name(item['column'], labels)})" + (" → " if zh else " as ") + str(item['output'])
        for item in spec.get("aggregations") or ()
    ]
    if zh:
        return f"按 {_names(spec.get('group_by') or (), labels)} 分组汇总，" + "，".join(parts)
    return f"One row per {_names(spec.get('group_by') or (), labels)} with " + ", ".join(parts)


def _describe_fill_missing(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    parts = []
    for item in spec.get("strategies") or ():
        column, strategy = _name(item["column"], labels), item["strategy"]
        if zh:
            value = _value(item.get("value")) if strategy == "constant" else strategy
            parts.append(f"删除 {column} 缺失的行" if strategy == "drop_rows" else f"用 {value} 填补 {column}")
        elif strategy == "drop_rows":
            parts.append(f"drop rows missing {column}")
        elif strategy == "constant":
            parts.append(f"fill {column} with {_value(item.get('value'))}")
        else:
            parts.append(f"fill {column} with its {strategy}")
    if zh:
        return (f"按 {_names(spec['group_by'], labels)} 分组，" if spec.get("group_by") else "") + "，".join(parts)
    grouping = f" within each {_names(spec['group_by'], labels)} group" if spec.get("group_by") else ""
    return "Missing values: " + "; ".join(parts) + grouping


_FREQUENCY_WORDS = {"D": "daily", "W": "weekly", "M": "monthly", "Q": "quarterly", "Y": "yearly"}


def _describe_tsset(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    text = f"Declare {_FREQUENCY_WORDS.get(spec.get('frequency'), spec.get('frequency'))} time series on {_name(spec.get('time_column'), labels)}"
    if zh:
        text = f"以 {_name(spec.get('time_column'), labels)} 声明时间序列，频率 {spec.get('frequency')}"
    if spec.get("panel_id_column"):
        text += ("，面板个体 " if zh else ", panels by ") + _name(spec["panel_id_column"], labels)
    return text



def _describe_row_index(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    if zh:
        return f"按当前顺序从 {spec.get('start', 1)} 起编号，保存为 {spec.get('output')}"
    return f"Add {spec.get('output')}: each row's position in the current order, from {spec.get('start', 1)}"


def _describe_lag(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    lags = ", ".join(str(lag) for lag in spec.get("lags") or ())
    difference = spec.get("difference", 0)
    if zh:
        base = f"{difference} 期差分的" if difference else ""
        return f"添加 {_names(spec.get('columns') or (), labels)} 的{base}滞后项（{lags}）"
    base = f"{difference}-period differences of " if difference else ""
    return f"Add lag{'s' if len(spec.get('lags') or ()) > 1 else ''} {lags} of {base}{_names(spec.get('columns') or (), labels)}"


def _rule_source(value: Any, zh: bool) -> str:
    if isinstance(value, Mapping):
        return f"{_value(value['low'])}–{_value(value['high'])}"
    if zh and value in {"missing", "else"}:
        return "缺失" if value == "missing" else "其他"
    return str(value) if value in {"missing", "else"} else _value(value)


def _describe_recode(spec: Mapping[str, Any], labels: Labels, zh: bool = False) -> str:
    from .data_v2.rows import recode_label

    missing = "缺失" if zh else "missing"
    rules = ", ".join(
        f"{_rule_source(rule['from'], zh)} → {missing if rule['to'] is None else _value(recode_label(rule['to']))}"
        for rule in spec.get("rules") or ()
    )
    if zh:
        return f"将 {_name(spec.get('column'), labels)} 重新编码为 {spec.get('output')}（{rules}）"
    return f"Recode {_name(spec.get('column'), labels)} into new variable {spec.get('output')}: {rules}"


# -- validation (moved from the Agent's workflow contracts) -------------------


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{label} must be a non-empty string list")
    if len(set(value)) != len(value):
        raise ValueError(f"{label} must not contain duplicates")
    return list(value)


def _validate_merge(spec: Mapping[str, Any]) -> None:
    _strings(spec.get("keys"), "keys")
    if spec.get("how", "left") not in {"left", "right", "inner", "outer"}:
        raise ValueError("how must be left, right, inner, or outer")
    indicator = spec.get("indicator")
    if indicator is not None and not (indicator is True or (isinstance(indicator, str) and indicator.strip())):
        raise ValueError("indicator must be true or a non-empty string")


def _validate_append(spec: Mapping[str, Any]) -> None:
    if spec.get("schema_policy", "exact") not in {"exact", "union"}:
        raise ValueError("schema_policy must be exact or union")


def _validate_reshape(spec: Mapping[str, Any]) -> None:
    direction = spec.get("direction")
    if direction == "wide_to_long":
        id_columns = _strings(spec.get("id_columns"), "id_columns")
        value_columns = _strings(spec.get("value_columns"), "value_columns")
        if set(id_columns) & set(value_columns):
            raise ValueError("id_columns and value_columns must be disjoint")
        if any(key in spec for key in ("index", "columns", "values")):
            raise ValueError("wide_to_long does not accept long_to_wide fields")
        var_name = _text(spec.get("var_name", "variable"), "var_name")
        value_name = _text(spec.get("value_name", "value"), "value_name")
        if var_name == value_name or var_name in id_columns or value_name in id_columns:
            raise ValueError("output names must not collide with id_columns")
    elif direction == "long_to_wide":
        index = _strings(spec.get("index"), "index")
        columns = _text(spec.get("columns"), "columns")
        values = _text(spec.get("values"), "values")
        if len(set(index + [columns, values])) != len(index) + 2:
            raise ValueError("index, columns, and values must be distinct")
        if any(key in spec for key in ("id_columns", "value_columns", "var_name", "value_name")):
            raise ValueError("long_to_wide does not accept wide_to_long fields")
    else:
        raise ValueError("direction must be wide_to_long or long_to_wide")


def _validate_subset(spec: Mapping[str, Any]) -> None:
    from . import data_operations as ops
    if spec.get("columns") is not None:
        _strings(spec.get("columns"), "columns")
    filters = spec.get("filters", [])
    if not isinstance(filters, list):
        raise ValueError("filters must be a list")
    filter_columns: list[str] = []
    for index, item in enumerate(filters):
        if not isinstance(item, Mapping):
            raise ValueError(f"filters[{index}] must be an object")
        column = _text(item.get("column"), f"filters[{index}].column")
        operator = item.get("op")
        if operator not in ops.SUBSET_FILTER_OPERATORS:
            raise ValueError(f"filters[{index}].op is not a closed comparison operator")
        has_value = "value" in item
        if operator in {"is_missing", "not_missing"} and has_value:
            raise ValueError(f"filters[{index}] must not carry value for {operator}")
        if operator not in {"is_missing", "not_missing"} and not has_value:
            raise ValueError(f"filters[{index}] requires value for {operator}")
        if operator in {"in", "not_in"} and (not isinstance(item.get("value"), list) or not item["value"]):
            raise ValueError(f"filters[{index}] value must be a non-empty list")
        if operator == "between":
            value = item.get("value")
            if not isinstance(value, list) or len(value) != 2:
                raise ValueError(f"filters[{index}] between requires two bounds")
            from .data_operations.common import decimal_literal

            numeric = [decimal_literal(bound) for bound in value]
            low, high = value if None in numeric else numeric
            try:
                if low > high:
                    raise ValueError(f"filters[{index}] lower bound exceeds upper bound")
            except TypeError as exc:
                raise ValueError(f"filters[{index}] bounds are not comparable") from exc
        filter_columns.append(column)
    equals = spec.get("equals", {})
    if not isinstance(equals, Mapping):
        raise ValueError("equals must be an object")
    overlap = set(equals) & set(filter_columns)
    if overlap:
        raise ValueError(f"equals and filters overlap: {', '.join(sorted(overlap))}")
    if spec.get("row_indices") is not None and (
        spec.get("row_index_range") is not None or spec.get("row_range") is not None
    ):
        raise ValueError("row_indices and row range are mutually exclusive")


def _validate_dedupe(spec: Mapping[str, Any]) -> None:
    _strings(spec.get("columns"), "columns")
    if spec.get("keep") not in {"first", "last"}:
        raise ValueError("keep must be first or last")


def _validate_rename(spec: Mapping[str, Any]) -> None:
    mapping = spec.get("mapping")
    if not isinstance(mapping, Mapping) or not mapping:
        raise ValueError("mapping must be a non-empty object")
    old, new = list(mapping), list(mapping.values())
    if any(not isinstance(item, str) or not item.strip() for item in old + new):
        raise ValueError("mapping names must be non-empty strings")
    if len(set(new)) != len(new):
        raise ValueError("mapping values must be distinct")


def _validate_aggregate(spec: Mapping[str, Any]) -> None:
    from . import data_operations as ops
    group_by = _strings(spec.get("group_by"), "group_by")
    aggregations = spec.get("aggregations")
    if not isinstance(aggregations, list) or not aggregations:
        raise ValueError("aggregations must be non-empty")
    outputs: set[str] = set()
    for item in aggregations:
        if not isinstance(item, Mapping):
            raise ValueError("aggregation must be an object")
        if item.get("func") not in ops.AGGREGATE_FUNCTIONS:
            raise ValueError("aggregation function is not registered")
        output = _text(item.get("output"), "aggregation.output")
        if output in outputs or output in group_by:
            raise ValueError(f"aggregation output collides: {output}")
        outputs.add(output)


def _validate_fill_missing(spec: Mapping[str, Any]) -> None:
    from . import data_operations as ops
    groups = _strings(spec["group_by"], "group_by") if "group_by" in spec else []
    strategies = spec.get("strategies")
    if not isinstance(strategies, list) or not strategies:
        raise ValueError("strategies must be non-empty")
    seen: set[str] = set()
    for item in strategies:
        if not isinstance(item, Mapping):
            raise ValueError("strategy must be an object")
        if set(item) - {"column", "strategy", "value"}:
            raise ValueError("fill_missing strategy contains unsupported fields")
        column = _text(item.get("column"), "strategy.column")
        strategy = item.get("strategy")
        if not isinstance(strategy, str) or strategy not in ops.FILL_MISSING_STRATEGIES:
            raise ValueError("strategy is not registered")
        if column in groups:
            raise ValueError("Do not impute a grouping column. Choose an independent group key.")
        if groups and strategy not in {"mean", "median", "mode"}:
            raise ValueError("Use group_by only with mean, median or mode strategies.")
        if column in seen:
            raise ValueError(f"declares duplicate column: {column}")
        seen.add(column)
        if strategy == "constant" and "value" not in item:
            raise ValueError("constant requires value")
        if strategy != "constant" and "value" in item:
            raise ValueError("value is only valid for constant")


def _validate_tsset(spec: Mapping[str, Any]) -> None:
    from . import data_operations as ops
    _text(spec.get("time_column"), "time_column")
    if spec.get("frequency") not in ops.TSSET_FREQUENCIES:
        raise ValueError("frequency is not registered")
    if spec.get("panel_id_column") == spec.get("time_column"):
        raise ValueError("panel and time columns must differ")


def _validate_lag(spec: Mapping[str, Any]) -> None:
    _strings(spec.get("columns"), "columns")
    lags = spec.get("lags")
    if not isinstance(lags, list) or not lags or any(
        type(lag) is not int or lag <= 0 for lag in lags
    ) or len(set(lags)) != len(lags):
        raise ValueError("lags must be unique positive integers")
    difference = spec.get("difference", 0)
    if type(difference) is not int or difference < 0:
        raise ValueError("difference must be non-negative")



def _validate_row_index(spec: Mapping[str, Any]) -> None:
    output = spec.get("output")
    if not isinstance(output, str) or not output.strip():
        raise ValueError("output must be a non-empty column name")
    if "start" in spec and type(spec["start"]) is not int:
        raise ValueError("start must be an integer")

# -- columns read and produced --------------------------------------------------


def _strs(values: Any) -> set[str]:
    return {str(item) for item in values or []}


def _subset_columns(spec: Mapping[str, Any]) -> set[str]:
    columns = _strs(spec.get("columns"))
    equals = spec.get("equals")
    if isinstance(equals, Mapping):
        columns |= _strs(equals)
    for item in spec.get("filters", []) or []:
        if isinstance(item, Mapping) and item.get("column"):
            columns.add(str(item["column"]))
    return columns


def _reshape_columns(spec: Mapping[str, Any]) -> set[str]:
    if spec.get("direction") == "wide_to_long":
        return _strs(spec.get("id_columns")) | _strs(spec.get("value_columns"))
    if spec.get("direction") == "long_to_wide":
        return _strs(spec.get("index")) | {str(spec[item]) for item in ("columns", "values") if spec.get(item)}
    return set()


def _reshape_outputs(spec: Mapping[str, Any], visible: set[str]) -> set[str]:
    if spec.get("direction") == "wide_to_long":
        return _strs(spec.get("id_columns")) | {str(spec.get("var_name", "variable")), str(spec.get("value_name", "value"))}
    # Long-to-wide output labels are data values, not declaration fields; keep
    # the deterministic index until runtime sees the materialized categories.
    return _strs(spec.get("index")) | {str(spec.get("values"))}


def _mapping_keys(spec: Mapping[str, Any], key: str) -> set[str]:
    value = spec.get(key)
    return _strs(value) if isinstance(value, Mapping) else set()


def _item_columns(spec: Mapping[str, Any], key: str) -> set[str]:
    return {str(item["column"]) for item in spec.get(key, []) or [] if isinstance(item, Mapping) and item.get("column")}


def _merge_outputs(spec: Mapping[str, Any], visible: set[str]) -> set[str]:
    # The secondary dataset's columns are a runtime-bound identity; the
    # projection keeps the known primary columns and a declared indicator.
    indicator = spec.get("indicator")
    if indicator is None:
        return set(visible)
    return {*visible, "_merge" if indicator is True else str(indicator)}


# -- declarations ----------------------------------------------------------------


def _declare(operation: str, contract: Mapping[str, Any], **parts: Any) -> None:
    register_data_operation(DataOperationDeclaration(operation=operation, **contract, **parts))


def _frame(**columns: Any):
    def create():
        import pandas as pd
        return pd.DataFrame(columns)
    return create


def _executor(name: str, *, checked_integers: bool | None = None):
    """Resolve calculation code only when this declaration is executed."""
    def execute(*args, **kwargs):
        from . import data_operations
        run = getattr(data_operations, name)
        if checked_integers is None:
            return run(*args, **kwargs)
        from .column_types import integer_promotion

        with integer_promotion(checked_integers):
            return run(*args, **kwargs)
    return execute


def _promoting(name: str):
    return dict(execute=_executor(name, checked_integers=True), operation_version="v2",
                previous_versions={"v1": _executor(name, checked_integers=False)})



def _source_check(operation):
    def check(left, parameters, right=None):
        from .data_operations import transforms

        return getattr(transforms, "_prepare_" + operation)(left, parameters, right)
    return check


def _impact(operation):
    def inspect(frame, parameters, output):
        from .data_operations import transforms

        return getattr(transforms, "_impact_" + operation)(frame, parameters, output)
    return inspect


_SECONDARY = {"secondary_run_id": "run_b", "secondary_node_id": "stage:raw", "secondary_artifact_id": "raw_b.csv"}

_declare(
    "merge", _MERGE_CONTRACT,
    referenced_columns=lambda spec: _strs(spec.get("keys")),
    output_columns=_merge_outputs,
    validate=_validate_merge,
    check_input=_source_check("merge"),
    **_promoting("_execute_merge"),
    describe=_describe_merge,
    secondary_input=True,
    binding_fields=tuple(_SECONDARY),
    example={**_SECONDARY, "keys": ["id"], "how": "left"},
    example_frame=_frame(id=[1, 2, 3], x=[1.0, 2.0, 3.0]),
    example_secondary_frame=_frame(id=[1, 2, 3], region=["north", "south", "west"]),
)
_declare(
    "append", _APPEND_CONTRACT,
    referenced_columns=lambda spec: _strs(spec.get("keys")),
    output_columns=lambda spec, visible: set(visible),
    validate=_validate_append,
    check_input=_source_check("append"),
    **_promoting("_execute_append"),
    describe=_describe_append,
    secondary_input=True,
    binding_fields=tuple(_SECONDARY),
    example={**_SECONDARY, "schema_policy": "exact"},
    example_frame=_frame(id=[1, 2], x=[1.0, 2.0]),
    example_secondary_frame=_frame(id=[3, 4], x=[3.0, 4.0]),
)
_declare(
    "reshape", _RESHAPE_CONTRACT,
    referenced_columns=_reshape_columns,
    output_columns=_reshape_outputs,
    validate=_validate_reshape,
    check_input=_source_check("reshape"),
    **_promoting("_execute_reshape"),
    describe=_describe_reshape,
    example={"direction": "wide_to_long", "id_columns": ["id"], "value_columns": ["y2020", "y2021"],
             "var_name": "year", "value_name": "income"},
    example_frame=_frame(id=[1, 2], y2020=[10.0, 12.0], y2021=[11.0, 13.0]),
)
_declare(
    "subset", _SUBSET_CONTRACT,
    referenced_columns=_subset_columns,
    output_columns=lambda spec, visible: set(visible) if spec.get("columns") is None else _strs(spec.get("columns")),
    validate=_validate_subset,
    execute=_executor("_execute_subset"),
    selects_input_rows=True,
    operation_version="v2",
    previous_versions={"v1": partial(_executor("_execute_subset"), exact=False)},
    describe=_describe_subset,
    example={"columns": ["id", "age"], "filters": [{"column": "age", "op": "between", "value": [25, 55]}]},
    example_frame=_frame(id=[1, 2, 3], age=[20.0, 30.0, 60.0], x=[1.0, 2.0, 3.0]),
)
_declare(
    "dedupe", _DEDUPE_CONTRACT,
    referenced_columns=lambda spec: _strs(spec.get("columns")),
    output_columns=lambda spec, visible: set(visible),
    validate=_validate_dedupe,
    impact=_impact("dedupe"),
    execute=_executor("_execute_dedupe"),
    describe=_describe_dedupe,
    example={"columns": ["id"], "keep": "first"},
    example_frame=_frame(id=[1, 1, 2], x=[1.0, 2.0, 3.0]),
)
_declare(
    "rename", _RENAME_CONTRACT,
    referenced_columns=lambda spec: _mapping_keys(spec, "mapping"),
    output_columns=lambda spec, visible: (visible - _mapping_keys(spec, "mapping"))
    | {str(value) for value in (spec.get("mapping") or {}).values()},
    validate=_validate_rename,
    check_input=_source_check("rename"),
    execute=_executor("_execute_rename"),
    describe=_describe_rename,
    example={"mapping": {"inc": "income"}},
    example_frame=_frame(id=[1, 2], inc=[10.0, 20.0]),
)
_declare(
    "aggregate", _AGGREGATE_CONTRACT,
    referenced_columns=lambda spec: _strs(spec.get("group_by")) | _item_columns(spec, "aggregations"),
    output_columns=lambda spec, visible: _strs(spec.get("group_by"))
    | {str(item["output"]) for item in spec.get("aggregations", []) if isinstance(item, Mapping) and item.get("output")},
    validate=_validate_aggregate,
    check_input=_source_check("aggregate"),
    execute=_executor("_execute_aggregate"),
    describe=_describe_aggregate,
    example={"group_by": ["region"], "aggregations": [{"column": "wage", "func": "mean", "output": "mean_wage"}]},
    example_frame=_frame(region=["north", "north", "south"], wage=[10.0, 12.0, 9.0]),
)
_declare(
    "fill_missing", _FILL_MISSING_CONTRACT,
    referenced_columns=lambda spec: _item_columns(spec, "strategies") | set(spec.get("group_by") or ()),
    output_columns=lambda spec, visible: set(visible),
    validate=_validate_fill_missing,
    impact=_impact("fill_missing"),
    execute=_executor("_execute_fill_missing", checked_integers=True),
    operation_version="v3",
    previous_versions={version: partial(_executor("_execute_fill_missing", checked_integers=checked), exact=False)
                       for version, checked in (("v1", False), ("v2", True))},
    describe=_describe_fill_missing,
    example={"strategies": [{"column": "hours", "strategy": "median"}]},
    example_frame=_frame(id=[1, 2, 3], hours=[40.0, None, 38.0]),
)
_declare(
    "tsset", _TSSET_CONTRACT,
    referenced_columns=lambda spec: {str(spec[key]) for key in ("time_column", "panel_id_column") if spec.get(key)},
    output_columns=lambda spec, visible: set(visible),
    validate=_validate_tsset,
    check_input=_source_check("tsset"),
    execute=_executor("_execute_tsset"),
    describe=_describe_tsset,
    example={"time_column": "year", "frequency": "Y"},
    example_frame=_frame(year=[2020, 2021, 2022], gdp=[1.0, 1.1, 1.2]),
)
_declare(
    "lag", _LAG_CONTRACT,
    referenced_columns=lambda spec: _strs(spec.get("columns")),
    output_columns=lambda spec, visible: {*visible, *(f"{column}_lag{lag}" for column in spec.get("columns", []) for lag in spec.get("lags", []))},
    validate=_validate_lag,
    check_input=_source_check("lag"),
    **_promoting("_execute_lag"),
    describe=_describe_lag,
    example={"columns": ["gdp"], "lags": [1]},
    example_frame=_frame(year=[2020, 2021, 2022], gdp=[1.0, 1.1, 1.2]),
)
_declare(
    "row_index", _ROW_INDEX_CONTRACT,
    referenced_columns=lambda spec: set(),
    output_columns=lambda spec, visible: {*visible, str(spec.get("output"))} if spec.get("output") else set(visible),
    validate=_validate_row_index,
    check_input=_source_check("row_index"),
    execute=_executor("_execute_row_index"),
    describe=_describe_row_index,
    example={"output": "period"},
    example_frame=_frame(ice=[3.1, 2.9, 3.4], cloud=[0.2, 0.4, 0.1]),
)


def _declare_recode() -> None:
    whole = {"type": "object", "additionalProperties": False, "required": ["integer"],
             "properties": {"integer": {"type": "string", "pattern": "^-?(0|[1-9][0-9]{0,19})$"}}}
    code = {"anyOf": [{"type": "number"}, {"type": "string", "minLength": 1}, whole, {"type": "null"}]}
    _declare(
        "recode",
        _contract(
            (
                "Recode one variable into a NEW variable by ordered rules (SPSS RECODE "
                "INTO): single values, closed numeric ranges {low, high}, \"missing\", and "
                "a final \"else\". First matching rule wins; to: a code, null (missing) or "
                "\"copy\". Values no rule covers are refused unless an else rule exists."
            ),
            fields={
                "column": "Existing source column; it is not changed.",
                "output": "Name of the new variable; must not exist yet.",
                "rules": "Ordered list of {from, to}.",
            },
            required=("column", "output", "rules"),
            schemas={
                "column": _nonempty_string(),
                "output": _nonempty_string(),
                "rules": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["from", "to"],
                        "additionalProperties": False,
                        "properties": {
                            "from": {
                                "anyOf": [
                                    {"type": "number"},
                                    _nonempty_string(),
                                    {
                                        "type": "object",
                                        "required": ["low", "high"],
                                        "additionalProperties": False,
                                        "properties": {"low": {"type": "number"}, "high": {"type": "number"}},
                                    },
                                ]
                            },
                            "to": code,
                        },
                    },
                },
            },
            natural_language_enabled=True,
        ),
        referenced_columns=lambda spec: {str(spec["column"])} if spec.get("column") else set(),
        output_columns=lambda spec, visible: visible | ({str(spec["output"])} if spec.get("output") else set()),
        validate=lambda spec: _executor("_recode_static_check")(spec) and None,
        impact=_impact("recode"),
        execute=_executor("_recode_into_new_column"),
        records_column_types=True,
        operation_version="v2",
        previous_versions={"v1": partial(_executor("_recode_into_new_column", checked_integers=False), version=1)},
        describe=_describe_recode,
        example={
            "column": "age",
            "output": "age_group",
            "rules": [
                {"from": {"low": 18, "high": 39}, "to": 1},
                {"from": {"low": 40, "high": 120}, "to": 2},
                {"from": "missing", "to": 9},
            ],
        },
        example_frame=_frame(age=[20.0, 45.0, None]),
    )


_declare_recode()
