"""Agent sessions, proposals, operations, navigation and the analysis loop.

Navigation refs and projections, events, hierarchy nodes, recovery actions and
intent decisions are the agent's own dataclasses (their JSON form is their
fields, None-valued optional fields omitted); proposals and operation records
are derived with view_of. Analysis-loop packets and plan diffs are versioned
contracts of their own and stay objects here.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from ...agent.analysis_loop_driver import AnalysisLoopDecision
from ...agent.events import AgentEvent
from ...agent.numeric_grounding import Finding
from ...agent.navigation import (
    AgentActivityEventItem,
    AgentActivityItem,
    AgentNavigationProjection,
    AgentNavigationRef,
)
from ...agent.proposals import ProposalConfirmation, ProposalDecision, ProposalRevision
from ...agent.plans import Plan, PlanProposalRef, PlanStep
from ...agent.turn_store import TurnRecord
from ...analysis_loop.recovery import RecoveryAction
from ...analysis_loop.validation import PacketStatus
from .common import JsonSchema, define_view, view_of, viewed
from .data_operations import OperationRecordView

# to_dict omits ``reason`` when there is none.
NavigationRefView = define_view(AgentNavigationRef, reason=NotRequired[str])
AgentEventView = viewed(AgentEvent)
FindingView = viewed(Finding)
RecoveryActionView = viewed(RecoveryAction)

ProposalConfirmationView = view_of(ProposalConfirmation, "ProposalConfirmationView", record_type=Literal["confirmation"])
ProposalDecisionView = view_of(ProposalDecision, "ProposalDecisionView", record_type=Literal["decision"])
PublicProposal = view_of(
    ProposalRevision,
    "PublicProposal",
    record_type=Literal["revision"],
    status=str,
    readable=list[str],
    session_grant_class=NotRequired[Literal["analyze", "derive", "modify"]],
    confirmation=NotRequired[ProposalConfirmationView],
    decision=NotRequired[ProposalDecisionView],
)
ActivityOperationItem = view_of(AgentActivityItem, "ActivityOperationItem", kind=Literal["operation"])
ActivityEventItem = view_of(AgentActivityEventItem, "ActivityEventItem", kind=Literal["event"])
IntentDecisionView = view_of(AnalysisLoopDecision, "IntentDecisionView", omit=("packets",))
PlanProposalRefView = view_of(PlanProposalRef, "PlanProposalRefView")
AgentPlanStepView = view_of(PlanStep, "AgentPlanStepView", permission_class=str,
                          proposal_ref=NotRequired[PlanProposalRefView],
                          completed_operation_ids=NotRequired[list[str]])
AgentTurnRecord = view_of(TurnRecord, "AgentTurnRecord")


class AgentPlanVersion(TypedDict):
    version: int
    status: str
    updated_at: str


class AgentPlanResponse(TypedDict):
    plan: AgentAnalysisPlan | None
    versions: list[AgentPlanVersion]


class AgentPlanMutationResponse(TypedDict):
    plan: AgentAnalysisPlan


class AgentPlanPreflightCheck(TypedDict):
    level: Literal["L0", "L1"]
    status: Literal["passed", "deferred", "blocked"]
    code: str
    message: str
    operation_id: NotRequired[str]
    workflow_step_id: NotRequired[str]
    columns: NotRequired[list[str]]
    parameter_fields: NotRequired[list[str]]


class AgentPlanPreflightSource(TypedDict):
    run_id: str
    node_ref: str
    artifact_id: str
    sha256: str


class AgentPlanPreflightStep(TypedDict):
    step_id: str
    status: Literal["ready", "deferred", "blocked"]
    checks: list[AgentPlanPreflightCheck]
    estimated_seconds: float | None
    source: NotRequired[AgentPlanPreflightSource]


class AgentPlanPreflightResponse(TypedDict):
    plan_id: str
    plan_version: int
    status: Literal["ready", "deferred", "blocked"]
    can_approve: bool
    steps: list[AgentPlanPreflightStep]


class PlanCriterionTextSlot(TypedDict):
    criterion_index: int


class PlanOutputSlot(TypedDict):
    step_id: str
    output_index: int


PlanCriterionSlot = PlanCriterionTextSlot | PlanOutputSlot


class PlanRequirementOperation(TypedDict):
    step_id: str
    operation_id: str
    spec: dict[str, Any]


class PlanRequirementDefinition(TypedDict):
    id: str
    covers: list[PlanCriterionSlot]
    operation: PlanRequirementOperation
    allow_not_applicable: NotRequired[bool]
    delivers: NotRequired[list[str]]


class PlanCausalTarget(TypedDict):
    estimand: Literal["ATT", "ATC", "ATE"]
    outcome: str
    treatment: str


class PlanCompletionView(TypedDict, total=False):
    scope: str
    playbooks: list[str]
    source: dict[str, Any]
    target: PlanCausalTarget
    targets: list[PlanCausalTarget]
    requirements: list[PlanRequirementDefinition]


AgentAnalysisPlan = view_of(Plan, "AgentAnalysisPlan", omit=("delivery_request_sha256",), steps=list[AgentPlanStepView],
                           completion=NotRequired[PlanCompletionView], completion_evidence=NotRequired[dict[str, Any]],
                           task_requirements=NotRequired[dict[str, Any]])


class PlanVerifiedArtifact(TypedDict):
    run_id: str
    artifact_id: str
    sha256: NotRequired[str]


class PlanAskedResult(TypedDict):
    result: Literal["confidence_interval", "robustness_check"]
    status: Literal["delivered", "missing"]


class PlanRequirementVerification(TypedDict):
    id: str
    status: str
    reason: str
    verified_artifacts: list[PlanVerifiedArtifact]
    delivers: NotRequired[list[PlanAskedResult]]


class MissingPlanStep(TypedDict):
    step_id: str
    title: str
    operation_ids: list[str]
    expected_outputs: list[str]
    reason: str


class VerifiedProposalOutput(TypedDict):
    step_id: str
    operation_id: str
    operation_record_id: str
    artifacts: list[PlanVerifiedArtifact]


class PlanCriteriaVerification(TypedDict):
    plan_id: str
    plan_version: int
    basis_sha256: str
    status: str
    requirements: list[PlanRequirementVerification]
    unbound_slots: list[PlanCriterionSlot]
    unchecked_requirements: NotRequired[list[str]]
    missing_plan_steps: NotRequired[list[MissingPlanStep]]
    verified_proposal_outputs: NotRequired[list[VerifiedProposalOutput]]


class AgentPlanVerificationResponse(TypedDict):
    plan_id: str
    plan_version: int
    status: str
    playbook_status: str
    criteria_not_machine_checked: NotRequired[bool]
    criteria_verification: PlanCriteriaVerification


class AgentTurnStateResponse(TypedDict):
    turns: list[AgentTurnRecord]


class HierarchyNodeView(TypedDict):
    """A node of the Agent hierarchy; leaves carry an empty ``children``."""

    ref: NavigationRefView
    status: str | None
    children: list[HierarchyNodeView]


NavigationProjectionView = view_of(
    AgentNavigationProjection, "NavigationProjectionView", hierarchy=NotRequired[HierarchyNodeView]
)


class NumericCheckUnverified(TypedDict):
    """Reply numbers no result supports, with the closest real values."""

    unverified: list[FindingView]


class NumericCheckFailed(TypedDict):
    """The check could not run; the reply carries an unchecked note."""

    error: str


class AgentCompactionView(TypedDict):
    """Where the earlier conversation was summarized (role ``summary``)."""

    trigger: str
    tokens_before: int
    #: The summary's numbers all appear in the messages it replaced.
    verified: bool
    unverified_numbers: list[str]
    summarized_messages: int


class AgentAttachment(TypedDict):
    attachment_id: str
    name: str
    kind: str
    media_type: str
    bytes: int
    sha256: str


class AgentContextPart(TypedDict):
    label: str
    tokens: int


class AgentContextUsage(TypedDict):
    """How full the next request is, as the server will send it."""

    estimated_tokens: int
    #: The same estimate by kind, largest first.
    breakdown: NotRequired[list[AgentContextPart]]
    window_tokens: int
    #: False: the model declares no window and ``window_tokens`` is assumed.
    window_declared: bool
    #: Above this the older conversation is summarized before the next step.
    compact_at_tokens: int


class AgentToolActivity(TypedDict):
    """What a tool step was about and how long the tool took; absent when unknown."""

    target: str | None
    seconds: float | None


class AgentSavedReport(TypedDict):
    run_id: str
    artifact_id: str
    sha256: str
    interim: NotRequired[Literal[True]]


class AgentVerification(TypedDict):
    """The delivery check beneath a reply, kept apart from the reply text."""

    status: Literal["verified", "unverified"]
    unverified: list[str]
    verified_results: int
    criteria_not_checked: NotRequired[bool]
    evidence_changed: NotRequired[bool]


class AgentUndoneOperation(TypedDict):
    """Something this reply's receipts say did not happen, kept apart from the reply text."""

    title: str
    state: Literal["prepared", "not_saved", "partial", "refused", "not_computed", "failed"]
    reason: str


class AgentMessage(TypedDict):
    saved_report: NotRequired[AgentSavedReport]
    entry_id: str
    #: When the entry was written (UTC, ISO 8601).
    at: str
    role: Literal["user", "assistant", "tool", "summary"]
    content: str
    name: str | None
    stop_reason: str | None
    error: str | None
    reasoning: NotRequired[str]
    attachments: NotRequired[list[AgentAttachment]]
    numeric_check: NotRequired[NumericCheckUnverified | NumericCheckFailed]
    withdrawn_by: NotRequired[Literal["number_check", "method_check", "convention_check", "convention_field_check",
                                        "period_check", "causal_choice_check", "proportion_check",
                                        "option_check", "plan_check", "delivery_check", "review"]]
    verification: NotRequired[AgentVerification]
    undone_operations: NotRequired[list[AgentUndoneOperation]]
    navigation: list[NavigationRefView]
    compaction: NotRequired[AgentCompactionView]
    activity: NotRequired[AgentToolActivity]


class AgentSession(TypedDict):
    session_id: str
    conversation_title: NotRequired[str]
    execution_mode: NotRequired[Literal["ask", "auto"]]
    role: Literal["main", "chain"] | None
    chain_id: str | None
    status: str | None
    context_fingerprint: str | None
    model: str | None
    provider_id: str | None
    context_window_tokens: int | None
    context: AgentContextUsage
    messages: list[AgentMessage]
    proposals: list[PublicProposal]
    #: Messages the person pinned as chapters, oldest first.
    chapters: list[AgentChapter]


class AgentChapter(TypedDict):
    entry_id: str
    title: str
    at: str


class AgentRestoredFocus(TypedDict):
    kind: Literal["project", "dataset", "node", "plan", "report"]
    id: str
    run_id: NotRequired[str | None]


class AgentRestoredLineage(TypedDict):
    run_id: str | None
    focus: AgentRestoredFocus | None


class AgentSessionChange(TypedDict):
    """A session after a rewind or fork, and the message to put back in the input."""

    session: AgentSession
    restored_prompt: str | None
    lineage: NotRequired[AgentRestoredLineage]


class AgentTurn(TypedDict):
    session: AgentSession
    assistant: AgentMessage
    status: str | None


class AgentTurnCancelling(TypedDict):
    status: Literal["cancelling"]
    session_id: str


class AgentMessageQueued(TypedDict):
    status: Literal["queued"]
    queue: Literal["steer", "follow_up"]
    session_id: str


class AgentAuditExport(TypedDict):
    """The session audit (a versioned audit document) with its renderings."""

    audit: dict[str, Any]
    markdown: str
    html: str


class AgentProposalList(TypedDict):
    proposals: list[PublicProposal]


class NavigationProjectionResponse(TypedDict):
    projection: NavigationProjectionView


class AgentActivity(TypedDict):
    activities: list[ActivityOperationItem]
    events: list[ActivityEventItem]
    hierarchy: HierarchyNodeView | None


class OperationCapability(TypedDict):
    operation_id: str
    operation_version: str
    effect_level: str
    scope: str
    scope_requirements: list[str]
    risk_level: str
    risk_authorization_policy: str
    confirmation_policy: str
    proposal_schema: JsonSchema
    editable_schema: JsonSchema
    executor: str
    reconciler: str
    diff_builder: str
    verification_builder: str
    ui_description: str
    example_prompts: list[str]
    natural_language_enabled: bool


class BoundaryItem(TypedDict):
    id: str
    label: str
    description: str


class CapabilityBoundary(TypedDict):
    advisory: list[BoundaryItem]
    unsupported: list[BoundaryItem]


class AgentCapabilities(TypedDict):
    project_root: str
    scope: str | None
    control_plane_mode: str
    workers: int
    capabilities: list[OperationCapability]
    boundary: CapabilityBoundary


class AnalysisSample(TypedDict):
    row_count: int | None
    row_order: list[Any]


class AnalysisLoopRunFacts(TypedDict):
    run_id: str
    status: str | None
    model: str | None
    contract_version: str | None
    covariance: str | None
    covariance_product: str | None
    covariance_wire: str | None
    entity_col: str | None
    stable_result_ids: list[str]
    primary_estimand: Any
    analysis_sample: AnalysisSample | None
    fingerprints: dict[str, Any]


class UnavailableRun(TypedDict):
    run_id: str
    status: Literal["unavailable"]


class AnalysisLoopPacketBundle(TypedDict):
    """One child run's terminal packets (each a versioned contract of its own)."""

    child_run_id: str
    source_run_id: str
    plan_diff: dict[str, Any] | None
    validation_packet: dict[str, Any]
    compare_packet: dict[str, Any] | None


class AnalysisLoopPackets(TypedDict):
    status: PacketStatus | Literal["absent"]
    run: AnalysisLoopRunFacts
    source_run: AnalysisLoopRunFacts | UnavailableRun | None
    packet: AnalysisLoopPacketBundle | None
    children: list[AnalysisLoopPacketBundle]


class AnalysisLoopContext(TypedDict):
    status: str
    context: dict[str, Any]
    registered_actions: list[RecoveryActionView]


class AnalysisLoopIntent(TypedDict):
    status: Literal["accepted", "rejected"]
    decision: IntentDecisionView
    registered_actions: list[RecoveryActionView]


class AnalysisLoopProposal(TypedDict):
    session_id: str
    proposal: PublicProposal
    plan_diff: dict[str, Any]
    registered_action: RecoveryActionView
    timings_ms: dict[str, float]
    status: Literal["pending"]


class ForkProposal(TypedDict):
    session_id: str
    source_session_entry_id: str
    proposal: PublicProposal
    navigation: NavigationRefView
    status: Literal["pending"]


class AgentOperationProjection(TypedDict):
    operation: OperationRecordView
    projection: NavigationProjectionView


class ProposalStatus(TypedDict):
    proposal: PublicProposal
    status: str


class ProposalDeclined(ProposalStatus):
    continue_after_decline: bool


class ProposalConfirmed(TypedDict):
    proposal: PublicProposal
    operation: OperationRecordView
    status: str


class OperationReconciled(TypedDict):
    operation: OperationRecordView
    status: str


class AgentPreview(TypedDict):
    reasoning: NotRequired[str]
    preparing: NotRequired[str]


class AgentEvents(TypedDict):
    events: list[AgentEventView]
    preview: NotRequired[AgentPreview]


class AgentInstructionLayer(TypedDict):
    """One layer of what the Agent reads at the start of a conversation."""

    kind: Literal["guide", "personal", "project"]
    path: str
    exists: bool
    #: The built-in guide is read-only.
    editable: bool
    content: str
    bytes: int


class AgentInstructions(TypedDict):
    #: General to specific; a later layer wins where they disagree.
    layers: list[AgentInstructionLayer]
    limit_bytes: int
    templates: dict[str, str]


class AgentInstructionsDraft(TypedDict):
    """The project template with the project's datasets and models filled in."""

    content: str


class AgentConversationFocus(TypedDict, total=False):
    kind: str
    id: str
    run_id: str | None
    label: str


class AgentConversation(TypedDict):
    """One conversation in the project's list."""

    session_id: str
    role: str | None
    #: The person's title, else a local summary of their first request.
    title: str
    #: True when the person named it.
    titled: bool
    #: What it is about (a node, the data, a report, the project).
    about: str
    focus: AgentConversationFocus | None
    created_at: str
    last_active: str
    messages: int
    replies: int
    archived: bool
    trashed: NotRequired[bool]
    origin_root: NotRequired[str]
    origin_session_id: NotRequired[str]
    activity: NotRequired[Literal["working", "waiting", "completed", "failed", "idle"]]
    status: str | None
    #: The conversation it branched from, if any.
    forked_from: str | None
    desktop_notifications: NotRequired[bool]
    desktop_notifications_supported: NotRequired[bool]
    desktop_notification_status: NotRequired[str | None]


class AgentConversations(TypedDict):
    conversations: list[AgentConversation]


class AgentConversationLocation(TypedDict):
    session_id: str


class AgentConversationDeleted(TypedDict):
    session_id: str
    deleted: bool


class OperationApprovalRevoked(TypedDict):
    approval_id: str
    status: Literal["revoked"]
    operation_record_id: str


class LauncherProjectProposal(TypedDict):
    operation_id: Literal["project.create"]
    parent: str
    name: str
    project_root: str


class LauncherAgentReply(TypedDict):
    scope: Literal["launcher"]
    reply: str
    proposal: LauncherProjectProposal | None
    usage: dict[str, int] | None
    usage_status: Literal["reported", "unavailable", "invalid"]
    usage_by_call: list[dict[str, int] | None]
