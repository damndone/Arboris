"""Generic provider-neutral agent loop for Workbench."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .compaction import CompactionPolicy
from .context import ContextBuilder
from .events import AgentEventStream
from .model import ModelAdapter
from .session import JsonlSessionRepository
from .tools import ToolCatalog, ToolRuntime
from .core_parts.budget import (  # noqa: F401  (re-exported)
    AgentCoreBusyError,
    AgentCoreContinuationError,
    AgentCoreBudgetError,
    AgentRunBudget,
)
from .core_parts.phase_driver import PhaseDriverMixin
from .core_parts.commands import CommandMixin
from .core_parts.turn_loop import TurnLoopMixin
from .core_parts.finish import FinishMixin
from .core_parts.lifecycle import LifecycleMixin


class AgentCore(PhaseDriverMixin, CommandMixin, TurnLoopMixin, FinishMixin, LifecycleMixin):
    """Run turns while keeping messages and normalized events durable."""

    def __init__(
        self,
        repository: JsonlSessionRepository,
        events: AgentEventStream,
        adapter: ModelAdapter,
        *,
        session_id: str,
        context_builder: ContextBuilder | None = None,
        tools: Iterable[dict[str, Any]] | ToolCatalog = (),
        tool_runtime: ToolRuntime | None = None,
        compaction_policy: CompactionPolicy | None = None,
        model_name: str | None = None,
        model_config_identity: Mapping[str, Any] | None = None,
        turn_journal=None,
    ) -> None:
        self.repository = repository
        from .progressive import progressive_disclosure

        self.progressive = progressive_disclosure()
        self.events = events
        self.adapter = adapter
        self.stream_progress = None
        self.session_id = session_id
        self.context_builder = context_builder or ContextBuilder(repository)
        self.tools = tools
        self.tool_runtime = tool_runtime
        self._reset_command()
        self._clear_command_result()
        self.operation_denied = None
        # Compaction (agent/compaction.py): None keeps the whole conversation.
        self.compaction_policy = compaction_policy
        self.model_name = model_name
        self.model_config_identity = dict(model_config_identity or {})
        self.phase_restorer = None
        self.turn_journal = turn_journal
        self.command_check = None
        self.input_checkpoint = None
        self.completion_check = None
        self.completion_reports_enabled = False
        self.initial_plan_context = None
        self.turn_end_observer = None
        self.research_review_context = None
        self.research_review_mode = lambda: "ask"


    @property
    def tools(self):
        return self._tools.select() if isinstance(self._tools, ToolCatalog) else self._tools

    @tools.setter
    def tools(self, tools):
        self._tools = tools if isinstance(tools, ToolCatalog) else list(tools)

    @property
    def tool_catalog(self):
        return self._tools if isinstance(self._tools, ToolCatalog) else ToolCatalog.explicit(self._tools)

    def attach_tools(
        self,
        tools: Iterable[dict[str, Any]] | ToolCatalog,
        tool_runtime: ToolRuntime,
    ) -> None:
        """Attach a scoped runtime before the agent starts running."""

        if self.phase != "idle":
            raise AgentCoreBusyError("tools can only be attached while agent is idle")
        self.tools = tools
        self.tool_runtime = tool_runtime


