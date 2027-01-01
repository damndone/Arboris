"""Typed specs, previews and effects of data operations, and their shared vocabulary."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, get_args
from ..predictive_research.contracts import FeatureRecipeV1


DataCastTarget = Literal["numeric", "string", "datetime"]


ALLOWED_CAST_TARGETS = frozenset(get_args(DataCastTarget))


DataCastOutputFormat = Literal["csv", "xlsx"]


ALLOWED_OUTPUT_FORMATS = frozenset(get_args(DataCastOutputFormat))


_SCHEMA_SIDECAR_SUFFIX = ".schema.json"


class DataColumnCastValidationError(ValueError):
    """Raised when a typed cast cannot be resolved or safely previewed."""


class StaleDataPreview(DataColumnCastValidationError):
    def __init__(self, fresh):
        super().__init__("data operation preview is stale")
        self.fingerprint = fresh.fingerprint


class BlockedDataPreview(DataColumnCastValidationError):
    def __init__(self, fresh):
        super().__init__("data operation preview is blocked")
        self.preview = fresh


@dataclass(frozen=True)
class WorkflowInput:
    """A workflow step has a pinned input digest and an execution key instead of a UI preview."""

    sha256: str
    execution_key: str
    binding: Mapping[str, Any] = field(default_factory=dict)
    root_input: bool = False

    def check_sources(self, source, secondary=None) -> None:
        if self.root_input and self.binding.get("schema_sha256") != source.schema_digest:
            raise DataColumnCastValidationError("workflow source type schema changed")
        pin = self.binding.get("secondary")
        if pin is None:
            return
        if secondary is None or pin != {
            "run_id": secondary.address[1], "node_ref": secondary.address[2], "artifact_id": secondary.address[3],
            "sha256": secondary.digest, "schema_sha256": secondary.schema_digest,
        }:
            raise DataColumnCastValidationError("workflow secondary source or type schema changed")


def require_data_preview(fresh, expected: str | WorkflowInput, source, secondary=None) -> str | None:
    if isinstance(expected, WorkflowInput):
        if not expected.execution_key or fresh.source_sha256 != expected.sha256:
            raise DataColumnCastValidationError("workflow source artifact fingerprint changed")
        expected.check_sources(source, secondary)
    elif fresh.fingerprint != expected:
        raise StaleDataPreview(fresh)
    if getattr(fresh, "status", "ready") != "ready":
        raise BlockedDataPreview(fresh)
    return expected.execution_key if isinstance(expected, WorkflowInput) else None


def validate_operation_source(spec) -> None:
    for name in ("source_run_id", "source_node_id", "source_artifact_id"):
        value = getattr(spec, name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")


def source_binding(spec, operation_id: str | None = None) -> dict[str, str]:
    return {
        "operation_id": spec.operation_id if operation_id is None else operation_id,
        "operation_version": spec.operation_version,
        "source_run_id": spec.source_run_id,
        "source_node_id": spec.source_node_id,
        "source_artifact_id": spec.source_artifact_id,
    }


def _preview_state(preview) -> dict[str, Any]:
    return {
        "schema_fingerprint_before": preview.schema_fingerprint_before,
        "schema_fingerprint_after": preview.schema_fingerprint_after,
        "fingerprint": preview.fingerprint,
        "downstream_invalidation": list(preview.downstream_invalidation),
        "status": preview.status,
    }


@dataclass(frozen=True)
class FeatureRecipeOperationSpecV1:
    source_run_id: str
    source_node_id: str
    source_artifact_id: str
    recipe: FeatureRecipeV1
    operation_id: str = "data.feature_recipe"
    operation_version: str = "v1"

    def __post_init__(self) -> None:
        validate_operation_source(self)
        if not isinstance(self.recipe, FeatureRecipeV1):
            raise TypeError("recipe must be a FeatureRecipeV1")
        self.recipe.validate()
        if self.recipe.source_artifact != self.source_artifact_id:
            raise ValueError("recipe source_artifact must match source_artifact_id")

    def to_dict(self) -> dict[str, Any]:
        return {
            **source_binding(self),
            "recipe": self.recipe.to_dict(),
        }


@dataclass(frozen=True)
class FeatureRecipePreview:
    spec: FeatureRecipeOperationSpecV1
    source_sha256: str
    row_count: int
    input_columns: tuple[str, ...]
    output_columns: tuple[str, ...]
    schema_fingerprint_before: str
    schema_fingerprint_after: str
    fingerprint: str
    downstream_invalidation: tuple[str, ...] = ()
    status: PreviewStatus = "ready"
    reason: str | None = None
    next_step: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.spec.to_dict(),
            "source_sha256": self.source_sha256,
            "row_count": self.row_count,
            "input_columns": list(self.input_columns),
            "output_columns": list(self.output_columns),
            **_preview_state(self),
            "reason": self.reason,
            "next_step": self.next_step,
        }


@dataclass(frozen=True)
class DataOperationEffect:
    execution_key: str
    artifact_id: str
    artifact_path: str
    recipe_artifact_id: str
    recipe_path: str
    child_node_id: str

    def to_dict(self) -> dict[str, str]:
        return {
            "execution_key": self.execution_key,
            "artifact_id": self.artifact_id,
            "artifact_path": self.artifact_path,
            "recipe_artifact_id": self.recipe_artifact_id,
            "recipe_path": self.recipe_path,
            "child_node_id": self.child_node_id,
        }


@dataclass(frozen=True)
class FeatureRecipeEffect(DataOperationEffect):
    pass


PreviewStatus = Literal["ready", "blocked"]
"""A preview is ready to confirm, or blocked with its reason."""


DataTransformOperation = Literal[
    "merge",
    "append",
    "reshape",
    "subset",
    "dedupe",
    "rename",
    "aggregate",
    "fill_missing",
    "tsset",
    "lag",
    "recode",
]


# Operations implemented before the declaration registry. Everything newer is
# declared in data_operation_registry and admitted from there.
def allowed_data_transform_operations() -> frozenset[str]:
    from ..data_operation_registry import data_operation_declarations

    return frozenset(declaration.operation for declaration in data_operation_declarations())


SUBSET_FILTER_OPERATORS = frozenset(
    {
        "eq",
        "ne",
        "gt",
        "ge",
        "lt",
        "le",
        "in",
        "not_in",
        "between",
        "is_missing",
        "not_missing",
    }
)


AGGREGATE_FUNCTIONS = frozenset(
    {"sum", "mean", "median", "min", "max", "count", "std"}
)


FILL_MISSING_STRATEGIES = frozenset(
    {"drop_rows", "constant", "mean", "median", "mode"}
)


TSSET_FREQUENCIES = frozenset({"D", "W", "M", "Q", "Y"})


@dataclass(frozen=True)
class DataTransformSpecV1:
    source_run_id: str
    source_node_id: str
    source_artifact_id: str
    operation: DataTransformOperation
    parameters: Mapping[str, Any] = field(default_factory=dict)
    secondary_run_id: str | None = None
    secondary_node_id: str | None = None
    secondary_artifact_id: str | None = None
    operation_version: str = "latest"

    def __post_init__(self) -> None:
        validate_operation_source(self)
        from ..data_operation_registry import get_data_operation

        declaration = get_data_operation(self.operation) if isinstance(self.operation, str) else None
        if declaration is None or declaration.operation != self.operation:
            raise DataColumnCastValidationError(
                "operation must be one of: " + ", ".join(sorted(allowed_data_transform_operations()))
            )
        if self.operation_version == "latest":
            object.__setattr__(self, "operation_version", declaration.operation_version)
        declaration.executor_for(self.operation_version)
        secondary = self.secondary_run_id, self.secondary_node_id, self.secondary_artifact_id
        if declaration.secondary_input and not all(isinstance(value, str) and value.strip() for value in secondary):
            raise ValueError(f"{self.operation} requires a secondary source artifact")
        if not declaration.secondary_input and any(value is not None for value in secondary):
            raise ValueError(f"{self.operation} does not accept a secondary source artifact")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("parameters must be an object")

    def to_dict(self) -> dict[str, Any]:
        return {
            **source_binding(self, f"data.{self.operation}"),
            "secondary_run_id": self.secondary_run_id,
            "secondary_node_id": self.secondary_node_id,
            "secondary_artifact_id": self.secondary_artifact_id,
            "parameters": dict(self.parameters),
        }


@dataclass(frozen=True)
class DataTransformPreview:
    spec: DataTransformSpecV1
    source_sha256: str
    secondary_source_sha256: str | None
    row_count_before: int
    row_count_after: int
    input_columns: tuple[str, ...]
    output_columns: tuple[str, ...]
    schema_fingerprint_before: str
    schema_fingerprint_after: str
    fingerprint: str
    downstream_invalidation: tuple[str, ...] = ()
    status: PreviewStatus = "ready"
    reason: str | None = None
    next_step: str | None = None
    impact: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.spec.to_dict(),
            "source_sha256": self.source_sha256,
            "secondary_source_sha256": self.secondary_source_sha256,
            "impact": dict(self.impact),
            "row_count_before": self.row_count_before,
            "row_count_after": self.row_count_after,
            "input_columns": list(self.input_columns),
            "output_columns": list(self.output_columns),
            **_preview_state(self),
            "reason": self.reason,
            "next_step": self.next_step,
        }


def _validate_cast(column, target_dtype) -> None:
    if not isinstance(column, str) or not column.strip():
        raise ValueError("column must be a non-empty string")
    if not isinstance(target_dtype, str) or target_dtype not in ALLOWED_CAST_TARGETS:
        raise ValueError("target_dtype must be one of: " + ", ".join(sorted(ALLOWED_CAST_TARGETS)))


@dataclass(frozen=True)
class DataColumnCastSpecV1:
    source_run_id: str
    source_node_id: str
    source_artifact_id: str
    column: str
    target_dtype: DataCastTarget
    operation_id: str = "data.column.cast"
    operation_version: str = "v1"

    def __post_init__(self) -> None:
        validate_operation_source(self)
        _validate_cast(self.column, self.target_dtype)

    def changes(self):
        return {"column": self.column, "target_dtype": self.target_dtype}

    def to_dict(self) -> dict[str, str]:
        return {**source_binding(self), **self.changes()}


@dataclass(frozen=True)
class DataColumnCastPreview:
    spec: DataColumnCastSpecV1
    source_sha256: str
    row_count: int
    before_dtype: str
    after_dtype: str
    success_count: int
    failure_count: int
    failure_examples: tuple[str, ...]
    new_missing_count: int
    schema_fingerprint_before: str
    schema_fingerprint_after: str
    fingerprint: str
    downstream_invalidation: tuple[str, ...] = field(default_factory=tuple)
    status: PreviewStatus = "ready"

    def __post_init__(self) -> None:
        object.__setattr__(self, "failure_examples", tuple(self.failure_examples))
        object.__setattr__(
            self,
            "downstream_invalidation",
            tuple(self.downstream_invalidation),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.spec.to_dict(),
            "source_sha256": self.source_sha256,
            "row_count": self.row_count,
            "before_dtype": self.before_dtype,
            "after_dtype": self.after_dtype,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "failure_examples": list(self.failure_examples),
            "new_missing_count": self.new_missing_count,
            **_preview_state(self),
        }


@dataclass(frozen=True)
class DataColumnCastEffect(DataOperationEffect):
    pass


@dataclass(frozen=True)
class DataCastItem:
    column: str
    target_dtype: DataCastTarget

    def __post_init__(self) -> None:
        _validate_cast(self.column, self.target_dtype)

    def to_dict(self) -> dict[str, str]:
        return {"column": self.column, "target_dtype": self.target_dtype}


@dataclass(frozen=True)
class DataColumnsCastSpecV1:
    source_run_id: str
    source_node_id: str
    source_artifact_id: str
    casts: tuple[DataCastItem, ...]
    output_format: DataCastOutputFormat = "csv"
    operation_id: str = "data.columns.cast"
    operation_version: str = "v1"

    def __post_init__(self) -> None:
        validate_operation_source(self)
        items = tuple(self.casts)
        if not all(isinstance(item, DataCastItem) or isinstance(item, (tuple, list)) and len(item) == 2
                   for item in items):
            raise ValueError("casts must contain column and target_dtype pairs")
        items = tuple(item if isinstance(item, DataCastItem) else DataCastItem(*item) for item in items)
        object.__setattr__(self, "casts", items)
        if not items:
            raise ValueError("casts must contain at least one column")
        columns = [item.column for item in items]
        if len(columns) != len(set(columns)):
            raise ValueError("casts must not contain a duplicate column")
        if not isinstance(self.output_format, str) or self.output_format not in ALLOWED_OUTPUT_FORMATS:
            raise ValueError(
                "output_format must be one of: " + ", ".join(sorted(ALLOWED_OUTPUT_FORMATS))
            )

    def changes(self):
        return {"casts": [item.to_dict() for item in self.casts], "output_format": self.output_format}

    def to_dict(self) -> dict[str, Any]:
        return {**source_binding(self), **self.changes()}


def cast_spec(operation_id, target) -> DataColumnCastSpecV1 | DataColumnsCastSpecV1:
    """Decode one reviewed cast without coercing intent or dropping malformed entries."""
    source = target.get("run_id"), target.get("node_ref"), target.get("artifact_id")
    extra = target.keys() - {"run_id", "node_ref", "artifact_id"}
    if operation_id == "data.column.cast" and extra == {"column", "target_dtype"}:
        return DataColumnCastSpecV1(*source, target["column"], target["target_dtype"])
    if operation_id != "data.columns.cast" or extra - {"casts", "output_format"}:
        raise ValueError("unexpected cast target fields")
    items = target.get("casts")
    if not isinstance(items, list) or not items:
        raise ValueError("casts must be a non-empty list")
    if any(not isinstance(item, dict) or item.keys() != {"column", "target_dtype"} for item in items):
        raise ValueError("cast items must specify exactly column and target_dtype")
    return DataColumnsCastSpecV1(*source, tuple(DataCastItem(**item) for item in items), target.get("output_format", "csv"))


@dataclass(frozen=True)
class DataColumnCastItemResult:
    column: str
    target_dtype: DataCastTarget
    before_dtype: str
    after_dtype: str
    success_count: int
    failure_count: int
    failure_examples: tuple[str, ...]
    new_missing_count: int
    status: PreviewStatus

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "target_dtype": self.target_dtype,
            "before_dtype": self.before_dtype,
            "after_dtype": self.after_dtype,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "failure_examples": list(self.failure_examples),
            "new_missing_count": self.new_missing_count,
            "status": self.status,
        }


@dataclass(frozen=True)
class DataColumnsCastPreview:
    spec: DataColumnsCastSpecV1
    source_sha256: str
    row_count: int
    items: tuple[DataColumnCastItemResult, ...]
    schema_fingerprint_before: str
    schema_fingerprint_after: str
    fingerprint: str
    downstream_invalidation: tuple[str, ...] = field(default_factory=tuple)
    status: PreviewStatus = "ready"

    def to_dict(self) -> dict[str, Any]:
        return {
            **source_binding(self.spec),
            "casts": [item.to_dict() for item in self.spec.casts],
            "source_sha256": self.source_sha256,
            "row_count": self.row_count,
            "items": [item.to_dict() for item in self.items],
            **_preview_state(self),
        }


@dataclass(frozen=True)
class DataColumnsCastEffect(DataOperationEffect):
    pass
