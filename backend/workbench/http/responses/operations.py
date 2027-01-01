"""Provider-independent operation discovery contracts."""

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from .common import JsonSchema


class OperationAvailability(TypedDict):
    status: Literal["available", "needs_target", "needs_parameters", "unavailable"]
    reason_code: str
    message: str


class OperationFieldHint(TypedDict):
    control: Literal["text", "number", "checkbox", "select", "list", "object"]
    required: bool


class OperationExecution(TypedDict):
    kind: Literal["workflow", "dedicated", "unavailable"]
    method: str | None
    path: str | None
    confirmation_path: NotRequired[str]
    request_schema: NotRequired[JsonSchema]
    # Dedicated operations: where in the workbench a person operates it.
    surface: NotRequired[Literal["graph", "data", "table", "notebook", "new_analysis", "analyze", "agent"]]


class SavedNativePredictionModel(TypedDict):
    run_id: str
    node_id: str
    artifact_id: str
    sha256: str
    label: str
    predictors: list[str]
    model_type: Literal["native_random_forest_regression", "native_random_forest_classification"]


class OperationCatalogEntry(TypedDict):
    id: str
    version: str
    category: str
    name: str
    blurb: str
    group: str
    group_label: str
    group_order: int
    summary: str
    spec_schema: JsonSchema
    field_hints: dict[str, OperationFieldHint]
    target_requirements: list[str]
    confirmation_policy: str
    risk_level: str
    output_schema_ref: str | None
    declaration_source: str
    capability_ids: list[str]
    column_resolver: str | None
    execution: OperationExecution
    availability: OperationAvailability
    saved_models: NotRequired[list[SavedNativePredictionModel]]


class OperationCatalog(TypedDict):
    catalog_version: Literal["workbench.operations/v1"]
    total: int
    operations: list[OperationCatalogEntry]
    model_columns: NotRequired[list[str]]


class ManualArtifactRef(TypedDict):
    run_id: str
    artifact_id: str
    report_format: NotRequired[Literal["html", "pdf", "xlsx"]]


class ManualNodeRef(TypedDict):
    run_id: str
    node_id: str
    model: NotRequired[bool]


class CalculationAlternative(TypedDict):
    operation_id: str
    title: str


CalculationState = Literal["computed", "partial", "not_applicable", "refused", "failed", "blocked", "cancelled", "pending"]


class CalculationOutcome(TypedDict):
    """What a step's calculation came to, apart from whether the step ran."""

    state: CalculationState
    reason: NotRequired[str]
    alternatives: NotRequired[list[CalculationAlternative]]


class OperationCalculation(TypedDict):
    state: CalculationState | None
    steps: dict[str, CalculationOutcome]


class ManualStepStatus(TypedDict):
    step_id: str
    operation_id: str
    display_name: NotRequired[str]
    spec: dict[str, Any]
    status: str
    artifact_refs: list[ManualArtifactRef]
    node_refs: list[ManualNodeRef]
    row_counts: dict[str, int]
    error: str | None
    calculation: NotRequired[CalculationOutcome]


class ResearchDesign(TypedDict):
    id: str
    title: str
    schema: JsonSchema


class ResearchCatalog(TypedDict):
    intents: list[ResearchDesign]


class ResearchResult(TypedDict):
    label: str
    value: float | str
    refs: list[str]


class ResearchInputCheck(TypedDict):
    step_id: str
    status: Literal["passed", "deferred"]
    code: str


class ResearchSummary(TypedDict):
    intent: dict[str, Any]
    assumptions: list[str]
    input_checks: NotRequired[list[ResearchInputCheck]]
    results: NotRequired[list[ResearchResult]]


class ManualOperationResponse(TypedDict):
    request_id: str
    preview_id: str
    fingerprint: str
    revision: int
    status: str
    confirmation_required: bool
    workflow_id: str | None
    operation_record_id: str | None
    target: dict[str, str]
    expected_effect: list[str]
    risks: list[str]
    steps: list[ManualStepStatus]
    error: dict[str, object] | None
    calculation: NotRequired[CalculationOutcome]
    research: NotRequired[ResearchSummary]
    next_actions: NotRequired[list[str]]
