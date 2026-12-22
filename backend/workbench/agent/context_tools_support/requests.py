"""Requests: bounded read-only context projection."""

from __future__ import annotations
from dataclasses import dataclass
import re
from collections.abc import Mapping
from typing import Any, Iterable, Protocol
from ...services.pinned_run_directory import PROJECT_RUN_ID_RE as _PROJECT_RUN_ID_RE
from ..operations import OperationRegistry
from ..tools import ToolDefinition


@dataclass(frozen=True)
class NodeInspection:
    request_id: str
    owner_run_id: str
    op_node_id: str
    active_head_run_id: str


@dataclass(frozen=True)
class InspectNodeContextRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectOperationContractRequest(NodeInspection):
    operation_id: str
    operation_version: str = "v1"
    #: For operation.multi_step: the steps whose full specifications to return.
    #: Without it the contract lists every step briefly (v1.9.1 M0: the whole
    #: vocabulary was 250 KB per call and stayed in every later request).
    step_operation_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class InspectDiagnosticsRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectResultSummaryRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectTimeSeriesSummaryRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectRepeatedMeasuresRecipeRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectArtifactPreviewRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectDataSchemaRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectCompletedOperationsRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectNotebookWorkflowResultsRequest(NodeInspection):
    pass


@dataclass(frozen=True)
class InspectOperationArtifactRequest(NodeInspection):
    operation_record_id: str
    artifact_id: str
    select: Mapping[str, Any] | None = None
    status_focus: tuple[str, str] = ("", "")


@dataclass(frozen=True)
class InspectProjectModelCoefficientsRequest:
    """A bounded, project-wide lookup of persisted model estimates."""

    run_ids: tuple[str, ...]
    terms: tuple[str, ...]


@dataclass(frozen=True)
class InspectProjectDatasetSchemaRequest:
    """A bounded, project-wide lookup of one persisted dataset schema."""

    run_id: str


@dataclass(frozen=True)
class ListProjectDatasetsRequest:
    """List graph-backed dataset identities with optional bounded detail."""

    detail_for: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True)
class InspectProjectNumericSummaryRequest:
    """Read persisted aggregate numeric facts without exposing source rows."""

    run_id: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class InspectProjectModelFigureEvidenceRequest:
    """Read bounded numeric evidence for explicitly named model figures."""

    figures: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class InspectProjectLinearInteractionEffectsRequest:
    """Compute OLS interaction slopes from persisted coefficients and means."""

    effects: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class InspectProjectCoefficientTransformsRequest:
    """Apply a small closed set of numeric transforms to stored coefficients."""

    transforms: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class InspectProjectNotebookWorkflowResultsRequest:
    """Discover committed Notebook workflow receipts for visible project runs."""

    run_ids: tuple[str, ...]


@dataclass(frozen=True)
class InspectProjectStatisticalEvidenceRequest:
    """Read the persisted statistics evidence packet for visible project runs."""

    run_ids: tuple[str, ...]


class OperationContractUnavailableError(ValueError):
    """The selected node has no resolvable contract for the requested operation."""


class WorkbenchContextProvider(Protocol):
    """Explicit project-scoped source for read-only Agent context."""

    def global_tool_definitions(self, *, session_id: str, notebook_service: Any = None) -> Iterable[ToolDefinition]:
        """Return project readers for a main session."""

    def tool_definitions(
        self,
        *,
        chain_id: str,
        session_id: str,
        operation_registry: OperationRegistry | None = None,
        scope: str = "chain",
    ) -> Iterable[ToolDefinition]:
        """Return provider-owned, scope-bound read-only tool definitions."""


_FOREST_NODE_KEY = re.compile(r"[0-9a-f]{64}::(?P<node>.+)")


def _run_local_node_id(node_id: str) -> str:
    """``stage:raw`` from either ``stage:raw`` or the forest key
    ``<node_hash>::stage:raw`` the Main Agent sees in its project context.
    The run is named separately, so the hash adds nothing here."""

    match = _FOREST_NODE_KEY.fullmatch(node_id)
    return match.group("node") if match else node_id


SHOW_ROWS_MAX_LIMIT = 200


_MAX_PUBLIC_MODEL_PREDICTORS = 32

