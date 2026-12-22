"""Compatibility facade for modular, bounded Workbench context tools."""

from .family_evidence import bounded_model_family_evidence as _bounded_model_family_evidence

from .context_tools_support.requests import (
    InspectArtifactPreviewRequest,
    InspectDataSchemaRequest,
    InspectDiagnosticsRequest,
    InspectNodeContextRequest,
    InspectOperationArtifactRequest,
    InspectOperationContractRequest,
    InspectProjectDatasetSchemaRequest,
    InspectProjectModelCoefficientsRequest,
    InspectProjectModelFigureEvidenceRequest,
    InspectProjectStatisticalEvidenceRequest,
    InspectResultSummaryRequest,
    InspectTimeSeriesSummaryRequest,
    ListProjectDatasetsRequest,
    OperationContractUnavailableError,
    WorkbenchContextProvider,
    _run_local_node_id,
)
from .context_tools_support.coefficients import (
    _kernel_fixed_effects,
    _lmm_published_results,
    _public_requested_model_coefficients,
)
from .context_tools_support.summaries import (
    _bounded_inference,
    _bounded_persisted_model_facts,
    _bounded_result_summary,
    _bounded_statistics_evidence,
    _bounded_survey_design,
    _executed_covariance,
    _public_operation_artifact_result,
    _public_test_by_group,
    _read_manifest,
)
from .context_tools_support.figures import (
    _bounded_model_figure_numeric_source,
)
from .context_tools_support.analysis_loop import (
    AnalysisLoopContextError,
    AnalysisLoopPacketPayloadError,
    inspect_analysis_loop_context,
    parse_analysis_loop_packet_payloads,
    read_prediction_research_evidence,
)
from .context_tools_support.node_tools import NodeToolsMixin
from .context_tools_support.registration import RegistrationMixin
from .context_tools_support.datasets import DatasetsMixin
from .context_tools_support.model_tools import ModelToolsMixin
from .context_tools_support.workflow_results import WorkflowResultsMixin


class NodeOperationContextProvider(
    NodeToolsMixin,
    RegistrationMixin,
    DatasetsMixin,
    ModelToolsMixin,
    WorkflowResultsMixin,
):
    """Read node-operation context from one explicitly scoped project."""
