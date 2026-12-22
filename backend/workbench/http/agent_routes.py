"""Register Agent HTTP routes; implementations live with their responsibility owners."""
from __future__ import annotations
import json
from time import perf_counter
from fastapi import APIRouter, Response
from ..agent.analysis_loop_driver import forward_analysis_intent
from ..agent.audit_export import (
    build_agent_audit,
    render_agent_audit_html,
    render_agent_audit_markdown,
)
from ..agent.context_tools import (
    AnalysisLoopContextError,
    inspect_analysis_loop_context,
    parse_analysis_loop_packet_payloads,
)
from ..agent.chains import (
    ChainStore,
)
from ..agent.context_tools import NodeOperationContextProvider
from ..agent.context_tools import InspectNodeContextRequest
from ..analysis_loop.compare import ComparePacket
from ..analysis_loop.lifecycle import (
    AnalysisLoopProposalError,
    confirm_analysis_loop_proposal,
    create_analysis_loop_proposal,
)
from ..analysis_loop.plan import PlanBindingError, PlanDiff, PlanValidationError
from ..analysis_loop.recovery import RECOVERY_ACTIONS
from ..analysis_loop.resolver import (
    AnalysisLoopSourceResolutionError,
    resolve_analysis_loop_inputs,
    resolve_analysis_loop_run,
)
from ..analysis_loop.storage import (
    ComparePacketStore,
    PlanDiffStore,
    ValidationPacketStore,
)
from ..analysis_loop.validation import ValidationPacket
from ..agent.compaction import CompactionPolicy
from ..agent.core import AgentCore
from .agent_plan_requests import AgentPlanApproveRequest
from ..agent.events import AgentEventStream
from ..agent.operations import OperationRecordStore, OperationRegistry
from ..contracts.common.errors import OperationValidationError
from ..agent.orchestrator import WorkbenchOrchestrator
from ..contracts.common.envelope import OperationRequest
from ..agent.proposals import ProposalConfirmationError, ProposalStaleError, ProposalStore
from ..agent.session import EntryRef, JsonlSessionRepository
from ..agent.tools import ToolRegistry
from ..agent.protocol import (
    CHAIN_AGENT_PROTOCOL,
    CONTINUATION_NOTE,
    MAIN_AGENT_PROTOCOL,
    chain_agent_protocol as _chain_agent_protocol,
    ensure_current_global_protocol,
    step_vocabulary_lines as _step_vocabulary_lines,
)
from ..agent.turn_runtime import (
    DEFAULT_MAX_STEPS,
    DEFAULT_TIMEOUT_S,
    MODE_BUDGETS,
    active_turn_key as _active_turn_key,
    turn_budget,
    turn_registry,
)
from ..services.dataset_view import run_labels
from ..egress import egress_project
from ..llm.config import load_llm_config
from .responses.agent import (
    AnalysisLoopPackets,
)
from .typed_routes import TypedAPIRoute

# Preserve initialization order before loading the extracted implementation owners.
from .agent_route_requests import (
    AgentSessionCreateRequest,
    AgentTurnRequest,
    AgentContinueRequest,
    AgentResumeRequest,
)
from .agent_route_runtime import (
    _agent_llm_config,
    _agent_model_adapter,
    _agent_llm_configured,
    _ACTIVE_TURNS,
    _RESERVED_TURNS,
    _TURN_RESERVATION_LOCK,
    _reserve_turn,
    _release_turn,
)
from .agent_route_context import (
    _refresh_main_context,
    _ensure_current_global_protocol,
)
from .agent_route_projection import (
    _public_proposals,
)
from .agent_route_proposals import (
    _current_data_columns_cast_fingerprint,
)
from .agent_session_routes import (
    create_agent_session,
    get_agent_session,
    require_agent_session,
    get_agent_proposals,
)
from .agent_operation_routes import (
    _tell_agent_finished_outcomes,
    _tell_agent_the_outcome,
)
from .agent_route_permissions import (
    _project_permission_rules,
    _session_grants,
    _grant_for_session,
)
from .agent_turn_routes import (
    run_agent_turn,
    get_agent_plan,
    approve_agent_plan,
    continue_agent_turn,
    _run_reserved_agent_turn,
    get_agent_turn_state,
    resume_agent_turn,
    abort_agent_turn,
    get_agent_events,
)
from .agent_session_routes import router as _router_0
from .agent_analysis_routes import router as _router_1
from .agent_fork_routes import router as _router_2
from .agent_operation_routes import router as _router_3
from .agent_turn_routes import router as _router_4
from .agent_launcher_routes import router as _router_5
router = APIRouter(route_class=TypedAPIRoute)

router.include_router(_router_0)

router.include_router(_router_1)

router.include_router(_router_2)

router.include_router(_router_3)

router.include_router(_router_4)

router.include_router(_router_5)
