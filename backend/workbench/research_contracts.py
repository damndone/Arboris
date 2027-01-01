"""Shared input validation and request-scoped compilation for Workbench research operations."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .contracts.common.errors import OperationValidationError

if TYPE_CHECKING:
    import pandas as pd


binding_notes: ContextVar[list[str] | None] = ContextVar("workbench_tool_notes", default=None)


def binding_note(text: str) -> None:
    """Record a normalization once for the current request, regardless of entry point."""
    notes = binding_notes.get()
    if notes is not None and text not in notes:
        notes.append(text)


SOURCE_CHECK_CELLS = 500_000
MAX_WORKFLOW_ROWS = 100_000
MAX_WORKFLOW_COLUMNS = 100


class P7PackAdapterError(ValueError):
    """Raised when a typed workflow request cannot be adapted safely."""


def require_pack_columns(frame: pd.DataFrame, bindings: Mapping[str, object]) -> None:
    requested: list[str] = []
    for value in bindings.values():
        if isinstance(value, str):
            requested.append(value)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            requested.extend(str(item) for item in value)
    missing = sorted(set(requested) - set(str(column) for column in frame.columns))
    if missing:
        raise P7PackAdapterError(
            "P7 pack source is missing bound column(s): " + ", ".join(missing)
            + ". Source columns: " + ", ".join(str(column) for column in frame.columns[:40])
            + (f" and {len(frame.columns) - 40} more" if len(frame.columns) > 40 else "")
        )


def long_panel_keys(outcomes: Sequence[str], options: Mapping[str, object]) -> tuple[str, str]:
    unit, time = options.get("unit_column"), options.get("time_column")
    if (type(unit) is not str or not unit or type(time) is not str or not time or len(outcomes) != 1
            or len({unit, time, outcomes[0]}) != 3 or "predictors" in options):
        raise P7PackAdapterError(
            "SYNTHETIC_CONTROL_LONG_SHAPE: long data needs distinct unit_column, time_column and one outcome column"
        )
    return unit, time


def unit_label(value: object) -> str:
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def synthetic_assignment(source: pd.DataFrame, outcomes: Sequence[str], options: Mapping[str, object]) -> dict:
    """Resolve user-bound indicators over unique keys, independent of panel row order."""
    import numpy as np
    import pandas as pd

    unit, time = long_panel_keys(outcomes, options)
    treated, post = options.get("treated_indicator_column"), options.get("post_indicator_column")
    if (not isinstance(treated, str) or not isinstance(post, str) or treated not in source or post not in source
            or len({treated, post, unit, time, outcomes[0]}) != 5):
        raise P7PackAdapterError("Bind distinct treated and post indicator columns on a long panel.")
    require_pack_columns(source, {"unit": unit, "time": time, "outcomes": outcomes})
    for column in (treated, post):
        if not source[column].isin((0, 1)).all():
            raise P7PackAdapterError(f"The indicator {column} requires complete 0/1 values.")
    if (not pd.api.types.is_numeric_dtype(source[time]) or not np.isfinite(source[time]).all()
            or source[time].hasnans or source[unit].hasnans):
        raise P7PackAdapterError("Assignment requires complete unit identifiers and finite numeric periods.")
    assigned = source[unit][source[treated].eq(1)].unique()
    if len(assigned) != 1 or not (source[unit].eq(assigned[0]) == source[treated].eq(1)).all():
        raise P7PackAdapterError(f"The indicator {treated} must mark exactly one unit in every period.")
    units = source[unit].unique()
    labels = {unit_label(label) for label in units}
    if len(labels) != len(units) or len(labels) < 3 or "" in labels:
        raise P7PackAdapterError("Use distinct unit labels with at least two donor units.")
    periods = source[post].eq(1).groupby(source[time], observed=True, sort=True)
    flags = periods.any()
    if not flags.equals(periods.all()) or not flags.is_monotonic_increasing or not flags.any() or (~flags).sum() < 2:
        raise P7PackAdapterError(f"The indicator {post} needs two or more pre periods then a common switch to post.")
    if len(flags) > 1024:
        raise P7PackAdapterError("For more than 1024 periods use explicit period lists in the full workflow.")
    return {"treated_unit": unit_label(assigned[0]), "pre_periods": list(flags.index[~flags]),
            "post_periods": list(flags.index[flags])}


class WorkflowCapabilityAdapterError(ValueError):
    """A request or result violated one adapter's typed boundary."""


class NoEstimableResult(WorkflowCapabilityAdapterError):
    """The method took a valid request and these columns give it nothing to estimate."""

    def __init__(self, message: str, *, reason: str, alternatives: list[str]) -> None:
        super().__init__(message)
        self.reason = reason
        self.alternatives = alternatives


def check_frame_size(frame: pd.DataFrame, operation_id: str) -> None:
    import pandas as pd

    if not isinstance(frame, pd.DataFrame):
        raise WorkflowCapabilityAdapterError(f"{operation_id} input must be a dataframe")
    if len(frame) > MAX_WORKFLOW_ROWS:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} refuses more than {MAX_WORKFLOW_ROWS} rows; sample or declare a bounded source"
        )
    if len(frame.columns) > MAX_WORKFLOW_COLUMNS:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} refuses more than {MAX_WORKFLOW_COLUMNS} columns in one workflow step"
        )


def check_frame_columns(
    frame: pd.DataFrame,
    columns: list[str],
    *,
    operation_id: str,
    numeric: bool = False,
) -> None:
    import pandas as pd

    check_frame_size(frame, operation_id)
    if not columns or any(type(column) is not str or not column for column in columns):
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} requires non-empty source column names"
        )
    if len(set(columns)) != len(columns):
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} source columns must be distinct"
        )
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} source column(s) are absent: {', '.join(missing)}"
        )
    if numeric:
        non_numeric = [
            column for column in columns
            if not pd.api.types.is_numeric_dtype(frame[column])
        ]
        if non_numeric:
            raise WorkflowCapabilityAdapterError(
                f"{operation_id} requires numeric source column(s): {', '.join(non_numeric)}"
            )


def check_numeric_inputs(frame: pd.DataFrame, request: Mapping[str, Any]) -> None:
    bindings = request["column_bindings"]
    columns = list(bindings["columns"]) if "columns" in bindings else [bindings["outcome"], *bindings["features"]]
    check_frame_columns(frame, columns, operation_id=request["operation_id"], numeric=True)


@dataclass(frozen=True)
class WorkflowCapabilityExecution:
    """The bounded result and optional frame; quant.replay uses a local companion table."""

    payload: dict[str, Any]
    output_frame: pd.DataFrame | None = None
    dataset_kind: str | None = None
    artifact_type: str = "workflow_capability_result"
    local_detail: dict[str, Any] | None = None


@dataclass(frozen=True)
class WorkflowCapabilityAdapter:
    """One adapter's request and result validators and its frame executor."""

    adapter_key: str
    validate_request: Callable[[str, Mapping[str, Any]], dict[str, Any]]
    execute: Callable[[pd.DataFrame, Mapping[str, Any]], WorkflowCapabilityExecution]
    validate_result: Callable[[str, Mapping[str, Any]], None]
    preflight: Callable[[pd.DataFrame, Mapping[str, Any]], None] | None = None
    required_module: str | None = None
    numeric_bindings: bool = False

    def __post_init__(self):
        if self.numeric_bindings and self.preflight is None:
            object.__setattr__(self, "preflight", check_numeric_inputs)

    def validate(self, request):
        return self.validate_request(request["operation_id"], request)

    def input_limits(self) -> dict[str, Any]:
        limits = {"required_module": self.required_module} if self.required_module else {}
        if self.preflight is not None:
            limits.update(max_rows=MAX_WORKFLOW_ROWS, max_source_columns=MAX_WORKFLOW_COLUMNS)
        if self.numeric_bindings:
            limits["numeric_bindings"] = True
        return limits


def check_series_inputs(frame: pd.DataFrame, request: Mapping[str, Any]) -> None:
    bindings = request["column_bindings"]
    check_frame_columns(frame, [bindings["time"], bindings["value"]], operation_id=request["operation_id"])


def validate_statistical_option_shapes(operation_id, columns, options):
    from .statistical_tests import TEST_FAMILIES

    try:
        TEST_FAMILIES[operation_id.removeprefix("test.")].request.validate_options(operation_id, columns, options)
    except ValueError as exc:
        raise WorkflowCapabilityAdapterError(str(exc)) from exc


def check_statistical_inputs(frame: pd.DataFrame, request: Mapping[str, Any]) -> None:
    import pandas as pd

    operation_id, options = request["operation_id"], request["options"]
    columns = list(request["column_bindings"]["columns"])
    check_frame_columns(frame, columns, operation_id=operation_id)
    validate_statistical_option_shapes(operation_id, columns, options)
    numeric_targets = {
        column
        for column in columns
        if pd.api.types.is_numeric_dtype(frame[column])
    }
    reference_means = options.get("reference_means") or {}
    non_numeric_reference_means = sorted(set(reference_means) - numeric_targets)
    if non_numeric_reference_means:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} reference_means requires numeric source column(s): "
            + ", ".join(non_numeric_reference_means)
        )
    paired_columns = options.get("paired_columns") or ()
    non_numeric_pairs = sorted(
        {
            column
            for pair in paired_columns
            for column in pair
            if column not in numeric_targets
        }
    )
    if non_numeric_pairs:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} paired_columns requires numeric source column(s): "
            + ", ".join(non_numeric_pairs)
        )



def automatic_exploration_group(operation_id, spec):
    if operation_id != "statistical.explore" or "plots" in spec:
        return None
    from .statistical_exploration import GROUPABLE_OPERATIONS

    options = spec.get("options") or {}
    column = options.get("group_by")
    if (spec["operation"] in GROUPABLE_OPERATIONS and options.get("group_values") is None
            and isinstance(column, str)):
        return column
    return None


def check_exploration_groups(frame, column):
    from .combinators.by_group import ByGroupRefusal, check_group_cardinality

    try:
        check_group_cardinality(frame, column)
    except ByGroupRefusal as exc:
        message = exc.message
        if exc.code == "TOO_MANY_GROUPS":
            message += " Remove options.group_by for a pooled summary or select options.group_values."
        raise OperationValidationError(message) from exc


def _subset_values(frame, spec):
    from .data_operations.common import check_subset_filters

    return check_subset_filters(frame, spec)


def _network_roles(frame, spec):
    from .network_analysis import check_network_bindings

    return check_network_bindings(frame, spec)


def _numeric_derivation(frame, spec):
    import pandas as pd
    from .data_v2 import numeric_traits

    for recipe in spec["recipes"]:
        for name in recipe["input_columns"]:
            if name not in frame:
                return None
            values = frame[name]
            profile = numeric_traits(values)
            if profile is None:
                numeric = pd.to_numeric(values, errors="coerce")
                if (values.notna() & numeric.isna()).any():
                    raise ValueError(f"numeric derivation input is not numeric: {name}")
                positive = not (numeric <= 0).any()
            else:
                positive = profile.positive or not profile.observed
            if recipe["operator"] == "natural_log" and not positive:
                raise ValueError(f"natural_log requires strictly positive values: {name}")
    return "Numeric inputs and log domains checked. Output finiteness is checked during execution."


def _feature_input(frame, spec):
    import pandas as pd

    if spec["output"] in frame:
        raise ValueError(f"Feature output {spec['output']} already exists. Choose a new column.")
    parameters = spec["parameters"]
    recipe = spec["recipe_operation_id"]
    if recipe in {"log", "ratio"}:
        name = parameters["input" if recipe == "log" else "denominator"]
        if name not in frame:
            raise ValueError(f"Missing feature input {name}")
        values = pd.to_numeric(frame[name], errors="coerce")
        if values.isna().any() or (values <= 0 if recipe == "log" else values == 0).any():
            raise ValueError(f"Invalid {recipe} input {name}. Check missing values and the transformation domain.")
    return "Feature inputs and output binding checked. Results are not materialized."


def _transform(operation):
    from .data_operation_registry import get_data_operation

    if operation.startswith("data."):
        return get_data_operation(operation.removeprefix("data."))


_SOURCE_CHECKS = {"data.subset": _subset_values, "network.centrality": _network_roles,
                  "data.feature_recipe": _feature_input, "statistical.derive_numeric": _numeric_derivation}


def check_test_bindings(frame, operation, spec):
    if not operation.startswith("test.") or "source" in spec or spec.get("by_group"):
        return None
    from .statistical_tests import TEST_FAMILIES

    family = TEST_FAMILIES.get(operation.removeprefix("test."))
    if family and family.source_check:
        try:
            return family.source_check(frame, spec)
        except ValueError as exc:
            raise OperationValidationError(str(exc)) from exc


def _declared_columns(extractor_key, spec):
    columns: set[str] = set()
    if extractor_key == "statistical.explore":
        from .statistical_exploration_spec import exploration_columns

        columns.update(exploration_columns(spec.get("selected_columns") or (), spec.get("filters") or (),
                                           spec.get("options") or {}))
        for plot in spec.get("plots", []) or []:
            if isinstance(plot, Mapping):
                columns.update(str(plot[key]) for key in ("x_column", "y_column") if plot.get(key))
    elif extractor_key == "statistical.derive_boolean":
        for recipe in spec.get("recipes", []) or []:
            if isinstance(recipe, Mapping) and recipe.get("source_column"):
                columns.add(str(recipe["source_column"]))
    elif extractor_key == "statistical.derive_numeric":
        for recipe in spec.get("recipes", []) or []:
            if isinstance(recipe, Mapping):
                columns.update(
                    str(column) for column in recipe.get("input_columns", []) or []
                )
    elif extractor_key == "statistical.derived_group_summarize":
        columns.update(str(item) for item in spec.get("summarize_columns", []) or [])
        for group in spec.get("groups", []) or []:
            if isinstance(group, Mapping) and group.get("source_column"):
                columns.add(str(group["source_column"]))
    elif extractor_key == "model.genesis":
        from .contracts.model.family import family_context_columns, model_family_contract

        columns.update(
            family_context_columns(model_family_contract(spec.get("model_family")), spec)
        )
        if isinstance(spec.get("by_group"), str) and spec["by_group"]:
            columns.add(spec["by_group"])
        for branch in spec.get("branches", []) or []:
            if isinstance(branch, Mapping):
                if branch.get("outcome"):
                    columns.add(str(branch["outcome"]))
                columns.update(str(item) for item in branch.get("predictors", []) or [])
                columns.update(str(item) for item in branch.get("categorical", []) or [])
                for entry in branch.get("polynomials", []) or []:
                    if isinstance(entry, Mapping) and entry.get("column"):
                        columns.add(str(entry["column"]))
    elif extractor_key == "model.post_estimation":
        if spec.get("column"):
            columns.add(str(spec["column"]))
        for selector in spec.get("term_selectors", []) or []:
            if isinstance(selector, Mapping) and selector.get("column"):
                columns.add(str(selector["column"]))
    elif extractor_key and extractor_key.startswith("data."):
        operation = extractor_key.removeprefix("data.")
        from .data_operation_registry import get_data_operation

        declared = get_data_operation(operation)
        if declared is not None:
            columns.update(declared.referenced_columns(spec))
        elif operation == "feature_recipe":
            columns.update(str(item) for item in spec.get("inputs", []) or [])
    return columns


def workflow_fingerprint(value):
    """Preserve the sorted, compact JSON representation of persisted workflow v1 records."""
    import hashlib
    import json

    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(data.encode("utf-8")).hexdigest()


def input_request(operation, spec):
    return {"operation_id": operation, "input_mode": spec.get("input_mode"),
            "column_bindings": spec.get("column_bindings"), "options": spec.get("options")}


def reject_blocked_inputs(checks):
    for item in checks:
        if item["status"] == "blocked":
            raise OperationValidationError(
                f"workflow step {item['workflow_step_id']} ({item['operation_id']}) blocked: {item['message']}"
            )


def check_native_input(operation_id, spec, frame, project_root):
    from .native_research import validate_native_research_size

    validate_native_research_size(operation_id, spec, len(frame))
    if operation_id == "prediction.native_forest_apply" and project_root is not None:
        from .services.native_prediction_apply import preview_saved_forest

        preview_saved_forest(project_root, frame, spec["options"])


@dataclass(frozen=True, slots=True)
class ResearchContract:
    """Resolve the input policy and public requirements from the same live step declaration."""

    operation_id: str
    step: Any
    adapter: WorkflowCapabilityAdapter | None = None
    pack: Any = None
    revision: int = 0
    model_preflight: Callable | None = None

    def request(self, spec):
        if (self.adapter is None) == (self.pack is None):
            raise OperationValidationError(f"{self.operation_id} needs exactly one request validator.")
        from .contracts.workflow.contracts import with_field_defaults

        request = input_request(self.operation_id, with_field_defaults(self.step, spec))
        return validated_input(self.adapter or self.pack, request, self.revision)

    def bind(self, spec):
        """Return columns and the request used to resolve them, before any data-dependent checks."""
        extractor = self.step.column_extractor_key
        if extractor not in ("p7.pack", "workflow_capability"):
            return _declared_columns(extractor, spec), None
        request = self.request(spec)
        if extractor == "p7.pack":
            return set(self.pack.extract_columns(request)), request
        columns = set()
        if isinstance(request["options"].get("by_group"), str):
            columns.add(request["options"]["by_group"])
        for value in request["column_bindings"].values():
            if isinstance(value, str) and value:
                columns.add(value)
            elif isinstance(value, list):
                columns.update(
                    str(item) for item in value if isinstance(item, str) and item
                )
        return columns, request

    def limits(self) -> dict[str, Any]:
        from .statistical_tests import TEST_FAMILIES

        limits = self.adapter.input_limits() if self.adapter else {}
        if self.operation_id.startswith("test.") and (family := TEST_FAMILIES.get(self.operation_id[5:])):
            extra = family.input_limits
            if (not isinstance(extra, Mapping)
                    or extra.keys() - {"min_complete_rows", "min_columns", "min_distinct"}
                    or limits.keys() & extra.keys()
                    or any(type(value) is not int or value < 1 for value in extra.values())
                    or "min_distinct" in extra and "min_columns" not in extra):
                raise OperationValidationError(f"{self.operation_id}: declare only independent positive minima in input_limits.")
            limits.update(extra)
        return limits

    @property
    def input_check(self) -> str:
        from .native_research import NATIVE_RESEARCH_OPERATIONS
        from .statistical_tests import TEST_FAMILIES

        op, contract = self.operation_id, self.step
        if op in _SOURCE_CHECKS:
            return "source_bindings"
        if self.pack and self.pack.has_input_preflight:
            return "pack_validator" if contract.consumes_input_frame else "pack_parameters"
        test = TEST_FAMILIES.get(op.removeprefix("test.")) if op.startswith("test.") else None
        if test is not None and test.preflight is not None:
            return "test_validator"
        if op in NATIVE_RESEARCH_OPERATIONS:
            return "native_size_limit"
        if contract.model_reference_fields or contract.reference_resolver_key == "workflow.model_branch":
            return "model_binding"
        if contract.percentile_inputs:
            return "percentile_evidence"
        if contract.reference_resolver_key == "workflow.step_artifacts":
            return "report_evidence"
        if (entry := _transform(op)) and (entry.check_input or entry.impact):
            return "secondary_source" if entry.secondary_input else "transform_input"
        if self.adapter and self.adapter.preflight is not None:
            return "adapter_columns"
        if contract.produces_model_branches:
            return "family_dependent"
        if op == "statistical.explore":
            return "group_limit_if_applicable"
        return "deferred"

    def requirements(self, permission: str) -> dict[str, Any]:
        step = self.step
        data = {"permission": permission, "confirmation": step.confirmation_policy,
                "input_check": self.input_check, "consumes_frame": step.consumes_input_frame}
        data.update(self.limits())
        if step.produced_dataset_kind:
            data["produces_dataset"] = step.produced_dataset_kind
        if step.accepted_dataset_kinds:
            data["accepted_datasets"] = list(step.accepted_dataset_kinds)
        if step.produces_model_branches:
            data["produces_models"] = True
        if step.model_reference_fields:
            data["model_roles"] = list(step.model_reference_fields)
        if step.accepted_model_families:
            data["model_families"] = list(step.accepted_model_families)
        if step.accepted_model_covariances:
            data["model_covariances"] = list(step.accepted_model_covariances)
        if step.required_polynomial_degree:
            data["linear_and_polynomial_degree"] = step.required_polynomial_degree
        if step.percentile_inputs:
            data["requires_percentiles_for"] = step.percentile_inputs
        if step.proposal_notes:
            data["constraints"] = dict(step.proposal_notes)
        return data

    def check_source(self, frame, spec):
        return _SOURCE_CHECKS[self.operation_id](frame, spec)

    def check_transform(self, frame, spec, right):
        entry = _transform(self.operation_id)
        parameters = entry.parameters_of(spec)
        if entry.impact:
            return entry.impact(frame, parameters, None)
        entry.check_input(frame, parameters, right)


def unmet_input_limits(limits, rows, columns):
    """Only derive unmet conditions from the approved aggregate schema."""
    checks = {key: limits[key] for key, count in (("max_rows", rows), ("max_source_columns", len(columns)))
              if key in limits and count > limits[key]}
    if rows < limits.get("min_complete_rows", 0):
        checks["min_complete_rows"] = limits["min_complete_rows"]
    minimum = limits.get("min_distinct", 0)
    excluded = sum(type(n := c.get("distinct_non_null")) is int and 0 <= n < minimum for c in columns) if minimum else 0
    if len(columns) - excluded < limits.get("min_columns", 0):
        checks["min_columns"] = limits["min_columns"]
        if minimum:
            checks["min_distinct"] = minimum
    return checks


def input_check(level, status, code, message, **details):
    return {"level": level, "status": status, "code": code, "message": message, **details}



@dataclass
class _Compilation:
    graphs: dict = field(default_factory=dict)
    plans: dict = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    verified_sources: dict = field(default_factory=dict)
    owner_metadata: dict = field(default_factory=dict)
    active: bool = True


_compilation: ContextVar[_Compilation | None] = ContextVar("research_compilation", default=None)


def current_compilation():
    scope = _compilation.get()
    return scope if scope is not None and scope.active else None


@contextmanager
def workflow_compilation():
    """Share only immutable request checks. Expire copies inherited by asynchronous work at scope exit."""
    if current_compilation() is not None:
        yield
        return
    scope = _Compilation()
    token = _compilation.set(scope)
    try:
        yield
    finally:
        _compilation.reset(token)
        scope.active = False
        scope.graphs.clear()
        scope.plans.clear()
        scope.inputs.clear()
        scope.verified_sources.clear()
        scope.owner_metadata.clear()


def uses_saved_kernels(steps, preconditions=None):
    """Only operations declared to read saved models without source roles can skip the input frame."""
    if not steps or (preconditions or {}).get("design_column_types") is not None:
        return False
    from .contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    for step in steps:
        if isinstance(step, Mapping):
            op, spec = step.get("operation_id"), step.get("spec", {})
        else:
            op, spec = getattr(step, "operation_id", None), getattr(step, "spec", None)
        contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(op) if isinstance(op, str) else None
        if not contract or not contract.kernel_only_input or not isinstance(spec, Mapping) or "source" in spec:
            return False
    return True


def _structure(value, string_keys):
    if type(value) is dict:
        if string_keys and any(type(k) is not str for k in value):
            raise TypeError
        return (dict, frozenset((k if string_keys else _structure(k, False), _structure(v, string_keys))
                                for k, v in value.items()))
    if type(value) is list:
        return (list, tuple(_structure(v, string_keys) for v in value))
    if type(value) is float:
        return (float, value.hex())
    if type(value) in (str, int, bool) or value is None:
        return (type(value), value)
    raise TypeError


def structure_key(value, revision, *, string_keys=False):
    try:
        return revision, _structure(value, string_keys)
    except (TypeError, RecursionError):
        return None


def same_request(first, second):
    key = structure_key(first, None)
    return key is not None and key == structure_key(second, None)


def validated_input(owner, request, revision):
    if revision is None:
        return owner.validate(request)
    scope = current_compilation()
    key = structure_key(request, revision)
    if key is None:
        return owner.validate(request)
    if scope is None:
        return owner.validate(deepcopy(request))
    if (saved := scope.inputs.get(key)) is not None and saved[0] is owner:
        return deepcopy(saved[1])
    normalized = owner.validate(deepcopy(request))
    scope.inputs[key] = (owner, deepcopy(normalized))
    return normalized
