"""Typed, source-bound statistical exploration contracts. (spec)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Mapping, get_args


SCHEMA_VERSION = "statistical-exploration.v1"
STATA_QUANTILE_METHOD = "stata_summarize_detail_v1"
REPORTED_PERCENTILES = (1, 5, 10, 25, 50, 75, 90, 95, 99)

# Operations whose result is a per-variable summary of a row subset, so running
# them once per group is well defined. `corr` is excluded on purpose: a grouped
# correlation is a different result shape, and inventing one silently is how a
# request for pooled correlations would come back as something else.
GROUPABLE_OPERATIONS = frozenset({"summarize", "summarize_detail", "misstable", "tabulate"})


class StatisticalExplorationValidationError(ValueError):
    """Raised when a typed exploration request cannot be evaluated safely."""


def _canonical_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _canonical_value(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise StatisticalExplorationValidationError(
        f"filter value has unsupported type: {type(value).__name__}"
    )


ExplorationOperation = Literal[
    "summarize", "summarize_detail", "misstable", "tabulate", "corr", "derive_boolean", "scatter"
]
FilterOperator = Literal["eq", "neq", "lt", "lte", "gt", "gte", "in", "not_in", "between"]
# Spellings with one meaning; models write them in every round.
_FILTER_SPELLINGS = {"ne": "neq", "le": "lte", "ge": "gte", "==": "eq", "!=": "neq", "<": "lt", "<=": "lte", ">": "gt", ">=": "gte"}


@dataclass(frozen=True)
class FilterSpec:
    column: str
    operator: str
    value: Any
    predicate_version: int = 2

    OPERATORS: ClassVar[frozenset[str]] = frozenset(get_args(FilterOperator))

    def __post_init__(self) -> None:
        if not isinstance(self.column, str) or not self.column.strip():
            raise StatisticalExplorationValidationError("filter column must be non-empty")
        if not isinstance(self.operator, str):
            raise StatisticalExplorationValidationError("filter operator must be a string")
        object.__setattr__(self, "operator", _FILTER_SPELLINGS.get(self.operator, self.operator))
        if self.operator not in self.OPERATORS:
            raise StatisticalExplorationValidationError(
                f"filter operator is unsupported: {self.operator}"
            )
        _canonical_value(self.value)
        if self.operator in {"in", "not_in"}:
            if not isinstance(self.value, (list, tuple)) or not self.value:
                raise StatisticalExplorationValidationError(
                    f"filter operator {self.operator} requires a non-empty list value"
                )
        if self.operator == "between" and (not isinstance(self.value, (list, tuple)) or len(self.value) != 2):
            raise StatisticalExplorationValidationError("filter operator between requires [low, high]")

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "operator": self.operator,
            "value": _canonical_value(self.value),
        }


@dataclass(frozen=True)
class ExplorationSpec:
    operation: str
    selected_columns: tuple[str, ...]
    filters: tuple[FilterSpec, ...] = ()
    options: Mapping[str, Any] = field(default_factory=dict)
    derived_definitions: tuple[Mapping[str, Any], ...] = ()
    predicate_version: int = 2
    numerical_version: int = 2

    OPERATIONS: ClassVar[frozenset[str]] = frozenset(get_args(ExplorationOperation))
    READ_ONLY: ClassVar = GROUPABLE_OPERATIONS | {"corr", "scatter"}

    @classmethod
    def from_dict(cls, request: Mapping[str, Any]) -> ExplorationSpec:
        for key in ("filters", "selected_columns", "derived_definitions"):
            if key in request and not isinstance(request[key], (tuple, list)):
                raise StatisticalExplorationValidationError(f"{key} must be a list")
        version = request.get("predicate_version", 1 if "schema_version" in request else 2)
        if type(version) is not int or version not in (1, 2):
            raise StatisticalExplorationValidationError("Unknown filter version. Start a new exploration.")
        filters = []
        for index, item in enumerate(request.get("filters", ())):
            fields = set(item) if isinstance(item, Mapping) else set()
            if fields != {"column", "operator", "value"}:
                raise StatisticalExplorationValidationError(
                    f"statistical.explore filters[{index}] takes column, operator and value; "
                    f"it has {', '.join(sorted(map(str, fields))) or 'no fields'}.")
            filters.append(FilterSpec(**item, predicate_version=version))
        options = request.get("options", {})
        if not isinstance(options, Mapping):
            raise StatisticalExplorationValidationError("options must be a mapping")
        options = dict(options)
        if "missing_policy" in request:
            policy = request["missing_policy"]
            if options.setdefault("missing_policy", policy) != policy:
                raise StatisticalExplorationValidationError("Conflicting missing_policy declarations")
        return cls(operation=request["operation"], selected_columns=tuple(request.get("selected_columns") or ()),
                   filters=tuple(filters), options=options, predicate_version=version,
                   numerical_version=request.get("numerical_version", 1 if "schema_version" in request else 2),
                   derived_definitions=tuple(request.get("derived_definitions") or ()))

    @property
    def missing_policy(self) -> str:
        return {"corr": "listwise", "scatter": "complete_case_for_plot"}.get(self.operation, "variablewise")

    @property
    def numerical_fields(self):
        if self.numerical_version >= 2 and self.operation in {"corr", "derive_boolean", "summarize", "summarize_detail"}:
            return {"numerical_version": self.numerical_version}
        return {}

    def validate_policy(self):
        if self.options.get("missing_policy", self.missing_policy) != self.missing_policy:
            raise StatisticalExplorationValidationError(
                f"{self.operation} supports only {self.missing_policy} missing_policy")
        if self.options.get("group_by") is not None and self.operation not in GROUPABLE_OPERATIONS:
            raise StatisticalExplorationValidationError(
                f"{self.operation} does not support group_by; "
                "groupable operations are: " + ", ".join(sorted(GROUPABLE_OPERATIONS)))
        if self.operation == "scatter":
            x, y = self.options.get("x_column"), self.options.get("y_column")
            if not all(isinstance(key, str) and key.strip() for key in (x, y)):
                raise StatisticalExplorationValidationError("scatter requires x_column and y_column")
            if x == y:
                raise StatisticalExplorationValidationError("scatter x_column and y_column must differ")
            if self.selected_columns and set(self.selected_columns) != {x, y}:
                raise StatisticalExplorationValidationError("scatter selected_columns must match both axes")
        if self.operation in ("summarize_detail", "derive_boolean"):
            quantile_method(self.options)

    def __post_init__(self) -> None:
        if type(self.numerical_version) is not int or self.numerical_version not in (1, 2):
            raise StatisticalExplorationValidationError("Unknown numerical version. Start a new exploration.")
        if not isinstance(self.operation, str) or self.operation not in self.OPERATIONS:
            raise StatisticalExplorationValidationError(
                f"exploration operation is unsupported: {self.operation}"
            )
        columns = tuple(self.selected_columns)
        if any(not isinstance(column, str) or not column.strip() for column in columns):
            raise StatisticalExplorationValidationError(
                "selected columns must contain non-empty names"
            )
        if len(set(columns)) != len(columns):
            raise StatisticalExplorationValidationError(
                "selected columns must not contain duplicates"
            )
        if not all(isinstance(item, FilterSpec) for item in self.filters):
            raise StatisticalExplorationValidationError("filters must be FilterSpec values")
        if not isinstance(self.options, Mapping):
            raise StatisticalExplorationValidationError("options must be a mapping")
        _canonical_value(self.options)
        self.validate_policy()
        if "percentile_engine_version" in self.options and (
            self.operation != "summarize_detail" or self.options["percentile_engine_version"] not in ("v1", "v2")
        ):
            raise StatisticalExplorationValidationError("percentile_engine_version requires summarize_detail and v1 or v2")
        if 'frequency_weight' in self.options:
            if self.operation != 'tabulate':
                raise StatisticalExplorationValidationError('frequency_weight is supported only for tabulate; it cannot be ignored by another operation')
            if not isinstance(self.options['frequency_weight'], str) or not self.options['frequency_weight'].strip():
                raise StatisticalExplorationValidationError('frequency_weight must name a count column')
        if not isinstance(self.derived_definitions, (list, tuple)):
            raise StatisticalExplorationValidationError(
                "derived definitions must be a list"
            )
        _canonical_value(self.derived_definitions)
        object.__setattr__(self, "selected_columns", columns)
        object.__setattr__(self, "filters", tuple(self.filters))
        object.__setattr__(self, "derived_definitions", tuple(self.derived_definitions))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            **self.numerical_fields,
            **({"predicate_version": self.predicate_version} if self.predicate_version >= 2 and (
                any(_needs_decimal(item.value) for item in self.filters) or _needs_decimal(self.options.get("group_values"))
            ) else {}),
            "operation": self.operation,
            "selected_columns": list(self.selected_columns),
            "filters": [item.to_dict() for item in self.filters],
            "options": _canonical_value(self.options),
            "derived_definitions": _canonical_value(self.derived_definitions),
        }


def _needs_decimal(value):
    if isinstance(value, (tuple, list)):
        return any(_needs_decimal(entry) for entry in value)
    return isinstance(value, str) or (isinstance(value, (float, int)) and abs(value) > 2**53)


def derived_definition(options, selected=()) -> tuple[str, float, str, str]:
    source_column = options.get("source_column")
    if source_column is None and len(selected) == 1:
        source_column = selected[0]
    percentile = options.get("percentile")
    comparison = options.get("comparison")
    output_name = options.get("output_name")
    if not isinstance(source_column, str) or not source_column.strip():
        raise StatisticalExplorationValidationError(
            "derive_boolean requires a source_column"
        )
    if isinstance(percentile, bool) or not isinstance(percentile, (int, float)) or not 0 <= percentile <= 100:
        raise StatisticalExplorationValidationError(
            "derive_boolean percentile must be between 0 and 100"
        )
    if comparison not in ("lte", "gte"):
        raise StatisticalExplorationValidationError(
            "derive_boolean comparison must be lte or gte"
        )
    if not valid_output_name(output_name):
        raise StatisticalExplorationValidationError(
            "derive_boolean output_name must be a valid column name"
        )
    return source_column, float(percentile), comparison, output_name


def valid_output_name(name):
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is not None


def exploration_columns(selected, filters, options):
    roles = ("group_by", "frequency_weight", "x_column", "y_column", "source_column")
    names = dict.fromkeys(selected)
    for item in filters:
        if isinstance(item, FilterSpec):
            names[item.column] = None
        elif isinstance(item, Mapping) and item.get("column"):
            names[str(item["column"])] = None
    names.update((name, None) for key in roles if isinstance(name := options.get(key), str))
    return tuple(names)


def quantile_method(options: Mapping[str, Any]) -> str:
    method = options.get("quantile_method", STATA_QUANTILE_METHOD)
    if method != STATA_QUANTILE_METHOD:
        raise StatisticalExplorationValidationError(
            f"quantile method is unsupported: {method}"
        )
    return STATA_QUANTILE_METHOD


def canonical_spec_json(source_sha: str, spec: ExplorationSpec) -> str:
    if not isinstance(source_sha, str) or not source_sha:
        raise StatisticalExplorationValidationError("source SHA must be non-empty")
    return json.dumps(
        {"source_sha": source_sha, "spec": spec.to_dict()},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def exploration_fingerprint(source_sha: str, spec: ExplorationSpec) -> str:
    return hashlib.sha256(canonical_spec_json(source_sha, spec).encode("utf-8")).hexdigest()
