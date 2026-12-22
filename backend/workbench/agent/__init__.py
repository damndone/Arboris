"""Public Agent interfaces load when requested by the caller."""

from .. import AGENT_ENABLED, package_exports


def _verify_delivery(*args, **kwargs):
    from .delivery import delivery_check

    return delivery_check(*args, **kwargs)


if AGENT_ENABLED:
    from ..services.report_reviews import install_review_check

    install_review_check(_verify_delivery)


_EXPORTS = {
    "AgentCore": ".core",
    "AgentCoreBusyError": ".core",
    "AgentCoreBudgetError": ".core",
    "AgentCoreContinuationError": ".core",
    "AgentRunBudget": ".core",
    "AnalysisLoopContextError": ".context_tools",
    "AnalysisLoopPacketPayloadError": ".context_tools",
    "ChainStore": ".chains",
    "AgentEvent": ".events",
    "AgentEventStream": ".events",
    "InspectNodeContextRequest": ".context_tools",
    "InspectDiagnosticsRequest": ".context_tools",
    "InspectArtifactPreviewRequest": ".context_tools",
    "InspectOperationContractRequest": ".context_tools",
    "InspectResultSummaryRequest": ".context_tools",
    "NodeOperationContextProvider": ".context_tools",
    "WorkbenchContextProvider": ".context_tools",
    "inspect_analysis_loop_context": ".context_tools",
    "parse_analysis_loop_packet_payloads": ".context_tools",
    "AgentCommand": ".orchestrator",
    "OperationRecord": ".operations",
    "OperationDefinition": ".operations",
    "OperationRecordStore": ".operations",
    "OperationRecordTransitionError": ".operations",
    "OperationRegistry": ".operations",
    "OperationValidationError": "..contracts.common.errors",
    "UnknownOperationError": ".operations",
    "EntryRef": ".session",
    "ForkStore": ".chains",
    "JsonlSessionRepository": ".session",
    "ModelAdapter": ".model",
    "ModelRequest": ".model",
    "ModelStreamEvent": ".model",
    "OpenAICompatibleModelAdapter": ".model",
    "ProposalConfirmation": ".proposals",
    "ProposalConfirmationError": ".proposals",
    "ProposalRevision": ".proposals",
    "ProposalStaleError": ".proposals",
    "ProposalStore": ".proposals",
    "RerunExecutionRequest": ".chains",
    "RerunExecutionResult": ".chains",
    "RerunExecutor": ".chains",
    "SessionTreeEntry": ".session",
    "ToolContext": ".tools",
    "ToolDefinition": ".tools",
    "ToolRegistry": ".tools",
    "ToolResult": ".tools",
    "ToolRuntime": ".tools",
    "WorkbenchOrchestrator": ".orchestrator",
}


__all__, __getattr__, __dir__ = package_exports(globals(), _EXPORTS)
