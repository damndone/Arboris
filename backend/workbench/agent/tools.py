"""Allowlisted tool descriptors and provider-neutral tool execution."""

from __future__ import annotations

import inspect
import asyncio
import hashlib
import json
import logging
import pathlib
import re
import traceback
from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from threading import RLock
from typing import Any, Awaitable, Callable, Protocol

from jsonschema import Draft202012Validator

from ..research_contracts import binding_note as tool_note, binding_notes as _TOOL_NOTES, structure_key
from ..analysis_loop.lifecycle import AnalysisLoopSelectionError
from ..canonical import load_request_json as _strict_json
from ..services.operation_presentation import (
    project_value as _project_value,
    project_oversized as _project_oversized,
    fit_entries as _fit_entries,
    json_size as _json_size,
)
from .argument_repair import _close_open_brackets, _json_text_problem
from .bounds import listed
from .tool_arguments import (
    COORDINATE_SYNONYMS, ToolPermissionError, ToolVisibleError, _clamp_read_counts,
    _decode_encoded_fields, _lift_misplaced_fields, _rename_coordinate_synonyms,
    _specific_validation_errors, _validate_arguments, _without_nulls, _wrap_single_strings,
    declared_types, prepare_arguments,
)
from .tool_feedback import (
    ADDRESS_READERS, ARGUMENT_REPAIR_SCOPE, MAX_ALLOWED_PROPERTIES, MAX_VALIDATION_DETAIL_CHARS,
    MAX_VALIDATION_ERRORS, MAX_VALIDATION_MESSAGE_CHARS, _unexpected_field_help, explain_rejection,
    proposal_form_hint, validation_details,
)


_SCHEMA_CHECK_CACHE: OrderedDict[tuple, None] = OrderedDict()
_SCHEMA_CHECK_LOCK = RLock()


def _check_tool_schema(schema):
    key = structure_key(schema, None, string_keys=True)
    if key is not None:
        with _SCHEMA_CHECK_LOCK:
            if key in _SCHEMA_CHECK_CACHE:
                _SCHEMA_CHECK_CACHE.move_to_end(key)
                return
    Draft202012Validator.check_schema(schema)
    if key is not None and structure_key(schema, None, string_keys=True) == key:
        with _SCHEMA_CHECK_LOCK:
            _SCHEMA_CHECK_CACHE[key] = None
            _SCHEMA_CHECK_CACHE.move_to_end(key)
            if len(_SCHEMA_CHECK_CACHE) > 128:
                _SCHEMA_CHECK_CACHE.popitem(last=False)


_OVER_BUDGET = object()


def _bounded_tool_output(value: Any, budget: int) -> Any:
    """Return partial evidence instead of discarding an oversized tool result."""

    if _json_size(value) <= budget:
        return value
    if not isinstance(value, Mapping):
        projected = _project_oversized(value, budget)
        return _OVER_BUDGET if _json_size(projected) > budget else projected

    priority = (
        "request_id",
        "tool_id",
        "op_type",
        "model_type",
        "node",
        "canonical",
        "lineage",
        "result_summary",
        "time_series_summary",
        "workbench_notes",
    )
    keys = [key for key in priority if key in value]
    keys.extend(key for key in value if key not in priority and key not in {"status", "omitted_sections"})
    declared = value.get("omitted_sections")
    already_omitted = [str(item) for item in declared] if isinstance(declared, list) else []
    projected = _fit_entries(
        [(str(key), value[key]) for key in keys],
        budget,
        omitted_key="omitted_sections",
        truncated_key="truncated_sections",
        fixed={"status": "partial", "omitted_sections": []},
        already_omitted=already_omitted,
    )
    if _json_size(projected) > budget:
        projected = {"status": "partial", "omitted_sections": [*already_omitted, *map(str, keys)]}
        if _json_size(projected) > budget:
            return _OVER_BUDGET
    return projected


ToolHandler = Callable[[dict[str, Any], "ToolContext"], Any | Awaitable[Any]]


@dataclass(frozen=True)
class ToolContext:
    session_id: str
    metadata: dict[str, Any] = field(default_factory=dict)


def _is_agent_input_fault(exc: BaseException) -> bool:
    """Whether the model must read this message to make progress.

    Deliberately narrow: only refusals of agent-supplied input qualify.
    Internal faults keep surfacing a bare class name so no server detail
    reaches the provider.
    """

    return isinstance(exc, _agent_input_fault_types())


def _agent_input_fault_types() -> tuple[type[BaseException], ...]:
    from .chains import ChainHeadConflict
    from .context_tools import OperationContractUnavailableError
    from ..contracts.common.errors import OperationValidationError
    from ..analysis_loop.plan import PlanValidationError
    from ..analysis_loop.resolver import AnalysisLoopSourceResolutionError
    from .operation_definitions import UnknownOperationError

    return (OperationValidationError, OperationContractUnavailableError, AnalysisLoopSourceResolutionError,
            PlanValidationError, UnknownOperationError, ChainHeadConflict)


def agent_input_fault_names() -> frozenset[str]:
    """Error names of refusals raised while the Agent's own request was validated, before anything ran."""
    return frozenset(kind.__name__ for kind in _agent_input_fault_types())


def _error_site(exc: BaseException) -> str:
    """The innermost frame of an internal failure, as module:line; the id in the payload finds it in the log."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "unknown"
    last = frames[-1]
    return f"{pathlib.Path(last.filename).name}:{last.lineno}"


def _with_help(message: str) -> str:
    from .contract_help import help_for

    help_ = help_for(message)
    if not help_:
        return message
    return str(message)[:MAX_VALIDATION_MESSAGE_CHARS] + str(help_)[:MAX_VALIDATION_DETAIL_CHARS - MAX_VALIDATION_MESSAGE_CHARS]


def _input_fault_detail(message: str, *, operation_arguments=None, workflow_reader_available=False) -> dict[str, Any]:
    from .contract_help import retry_hint_for, workflow_input_detail, workflow_step_hint

    if operation_arguments is not None and (detail := workflow_input_detail(message, operation_arguments)):
        return detail

    detail: dict[str, Any] = {"message": _with_help(message)}
    if (hint := retry_hint_for(message)) is not None:
        detail["retry_hint"] = hint
    elif workflow_reader_available and (step := re.match(
            r"^(\S+) spec (?:contains unsupported|is missing required) field\(s\): ", message)):
        if workflow_step_hint(step.group(1)) is not None:
            detail["rejected_step_operation_id"] = step.group(1)
    return detail


@dataclass(frozen=True)
class ToolResult:
    tool_call_id: str
    tool_id: str
    ok: bool
    output: Any = None
    error: str | None = None
    error_details: list[dict[str, Any]] | None = None
    error_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
        }
        if self.error_details:
            payload["error_details"] = self.error_details
        if self.error_id is not None:
            payload["error_id"] = self.error_id
            payload["guidance"] = (
                f"Internal Workbench failure, id {str(self.error_id)[:16]}: this call changed nothing, and the same "
                "arguments will fail the same way. Do not resend them: continue another way, or answer and quote "
                "this id so a person can find the trace.")
        return payload


class ToolRuntime(Protocol):
    async def execute(
        self,
        tool_call: dict[str, Any],
        *,
        session_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Execute one already-normalized tool call."""


@dataclass(frozen=True)
class ToolDefinition:
    tool_id: str
    version: str
    input_schema: dict[str, Any]
    side_effect: str
    handler: ToolHandler
    scope_requirements: tuple[str, ...] = ()
    max_output_budget: int | None = None
    description: str = ""
    normalize: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    model_schema: dict[str, Any] | None = None

    def prepare_arguments(self, arguments):
        return prepare_arguments(self, arguments)

    def descriptor(self, project=None):
        view = self._view()
        return deepcopy(project(view) if project is not None else view)

    def _view(self):
        descriptor: dict[str, Any] = {
            "tool_id": self.tool_id,
            "version": self.version,
            "input_schema": self.model_schema if self.model_schema is not None else self.input_schema,
            "side_effect": self.side_effect,
            "scope_requirements": list(self.scope_requirements),
            "max_output_budget": self.max_output_budget,
        }
        if self.description:
            descriptor["description"] = self.description
        return descriptor


class ToolCatalog:
    """A scoped membership snapshot. Only selected definitions become model descriptors."""

    def __init__(self, entries, sequence=None, *, selected=None):
        self._selected = selected
        self._sequence = sequence
        self._entries = entries
        self.names = entries.keys()

    @classmethod
    def explicit(cls, tools):
        sequence = list(tools)
        return cls({tool["tool_id"]: tool for tool in sequence if "tool_id" in tool}, sequence)

    def for_request(self):
        return ToolCatalog(self._entries, self._sequence, selected={})

    def __getitem__(self, name):
        return self.project(name, None)

    def project(self, name, transform):
        key = (name, transform)
        if self._selected is not None and key in self._selected:
            return self._selected[key]
        entry = self._entries[name]
        if isinstance(entry, ToolDefinition):
            view = entry.descriptor(transform) if transform is not None else entry.descriptor()
        else:
            view = transform(entry) if transform is not None else entry
        if self._selected is not None:
            self._selected[key] = view
        return view

    def select(self, names=None, *, projections=None):
        projections = projections or {}
        if names is None and self._sequence is not None:
            return [fn(tool) if (fn := projections.get(tool.get("tool_id"))) else tool for tool in self._sequence]
        return [self.project(name, projections.get(name)) for name in self.names if names is None or name in names]

    def read_only_names(self):
        return {name for name, entry in self._entries.items()
                if (entry.side_effect if isinstance(entry, ToolDefinition) else entry.get("side_effect")) == "none"}

    def checkpoint_fields(self):
        return self._sequence if self._sequence is not None else [entry._view() for entry in self._entries.values()]

    def read_arguments(self, call):
        args = call.get("arguments")
        entry = self._entries.get(call["tool_id"])
        if isinstance(entry, ToolDefinition) and entry.side_effect == "none" and isinstance(args, dict):
            _, args = entry.prepare_arguments(args)
            args, failures = _validate_arguments(entry.input_schema, args)
            if failures and entry.normalize is None:
                return None
        return args


def tool_catalog(core):
    catalog = getattr(core, "tool_catalog", None)
    return catalog if catalog is not None else ToolCatalog.explicit(core.tools)


class ToolRegistry:
    """Explicit allowlist; AgentCore never discovers arbitrary functions."""

    def __init__(self, *, read_guard=None) -> None:
        self._definitions: dict[str, ToolDefinition] = {}
        self._read_guard = read_guard

    def register(self, definition: ToolDefinition) -> None:
        if definition.tool_id in self._definitions:
            raise ValueError(f"tool already registered: {definition.tool_id}")
        _check_tool_schema(definition.input_schema)
        if definition.model_schema is not None:
            _check_tool_schema(definition.model_schema)
        self._definitions[definition.tool_id] = definition

    def catalog(self):
        return ToolCatalog({name: self._definitions[name] for name in sorted(self._definitions)})

    def descriptors(self) -> list[dict[str, Any]]:
        return self.catalog().select()

    def is_read_only(self, tool_id: str) -> bool:
        definition = self._definitions.get(tool_id)
        return definition is not None and definition.side_effect == "none"

    def has_effect(self, tool_id: str) -> bool:
        definition = self._definitions.get(tool_id)
        return definition is not None and definition.side_effect != "none"

    def read_batches(self, calls):
        """Group adjacent read-only calls once. Unknown tools and effects always run alone."""
        groups = []
        previous_read = False
        for call in calls:
            read = self.is_read_only(str(call.get("tool_id", "")))
            if previous_read and read:
                groups[-1].append(call)
            else:
                groups.append([call])
            previous_read = read
        return groups

    async def execute(
        self,
        tool_call: dict[str, Any],
        *,
        session_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        tool_id = str(tool_call.get("tool_id", ""))
        call_id = str(tool_call.get("tool_call_id", ""))
        definition = self._definitions.get(tool_id)
        if definition is None:
            available = sorted(self._definitions)
            visible = listed(available, 24) or "(none)"
            requested = str(tool_id)[:200]
            return ToolResult(
                tool_call_id=call_id,
                tool_id=tool_id,
                ok=False,
                error="unknown_tool",
                error_details=[
                    {
                        "message": (
                            f"tool is not registered: {requested}. "
                            f"Use one of the registered tools: {visible}"
                        )
                    }
                ],
            )
        notes: list[str] = []
        notes_token = _TOOL_NOTES.set(notes)
        try:
            return await self._execute_defined(definition, tool_call, session_id=session_id, metadata=metadata)
        finally:
            _TOOL_NOTES.reset(notes_token)

    def recovery_policies(self, session_id, metadata, capability):
        """Check recovery against the same current policy snapshot as capability discovery."""
        from ..api_errors import WorkbenchAPIError

        if self._read_guard is None:
            return ()
        context = ToolContext(session_id=session_id, metadata=dict(metadata))
        try:
            self._read_guard("inspect_operation_contract", {"research_capability": capability}, context)
        except (ToolVisibleError, WorkbenchAPIError):
            return None
        return context.metadata.get("read_policies")

    def _design_error(self, schema, arguments, session_id, metadata, reader_schema):
        from ..research_orchestration import capability_patch

        intent = arguments.get("intent")
        design = intent.get("design") if isinstance(intent, dict) else None
        fields = schema.get("properties", {})
        forms = fields.get("intent", {}).get("oneOf", ())
        declared = [form.get("properties", {}).get("design", {}).get("const") for form in forms if isinstance(form, dict)]
        if ("compose" not in declared or "source" not in fields or not isinstance(design, str) or not design
                or arguments.keys() != {"source", "intent"} or design in declared
                or not Draft202012Validator(fields["source"]).is_valid(arguments["source"])):
            return None
        detail = {"path": "intent.design", "constraint": "enum",
                  "message": "Choose a declared design. A workflow capability belongs in intent.goals with "
                             "design=compose and its declared bindings. Keep the original source and method."}
        offered = (metadata or {}).get("request_tool_names", ())
        if (not reader_schema or self._read_guard is None
                or not {"inspect_operation_contract", "run_operation"} <= set(offered)):
            return detail
        policies = self.recovery_policies(session_id, metadata, design)
        patch = capability_patch(intent, policies) if policies else None
        if patch:
            example = {**detail, "example_arguments_patch": patch,
                       "example_scope": "Schema correction only. Resubmit for data checks, permissions and approval."}
            if _json_size(example) < MAX_VALIDATION_DETAIL_CHARS:
                return example
        return detail

    async def _execute_defined(self, definition, tool_call, *, session_id, metadata):
        tool_id = str(tool_call.get("tool_id", ""))
        call_id = str(tool_call.get("tool_call_id", ""))
        submitted, arguments = definition.prepare_arguments(tool_call.get("arguments", {}))
        if definition.normalize is not None and isinstance(arguments, dict):
            try:
                arguments = definition.normalize(arguments)
            except ToolVisibleError as exc:
                from ..refusals import refusal_fix

                return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False, error=type(exc).__name__,
                                  error_details=[{**_input_fault_detail(str(exc)), **refusal_fix(exc),
                                                  "validation_only": True}])
        reader_schema = None
        if tool_id == "run_operation":
            reader = self._definitions.get("inspect_operation_contract")
            scope = metadata or {}
            if (reader is not None and reader.side_effect == "none"
                    and ("request_tool_names" not in scope or reader.tool_id in (scope["request_tool_names"] or ()))
                    and ("allowed_operations" not in scope or "operation.multi_step" in (scope["allowed_operations"] or ()))):
                reader_schema = reader.input_schema

        arguments, failures = _validate_arguments(definition.input_schema, arguments)
        if failures:
            details = explain_rejection(self, definition, tool_call, submitted, arguments, failures,
                                        reader_schema=reader_schema, session_id=session_id, metadata=metadata)
            return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                              error="invalid_tool_arguments", error_details=details)
        try:
            context = ToolContext(session_id=session_id, metadata=dict(metadata or {}))
            output = await self._dispatch(definition, arguments, context)
            notes = _TOOL_NOTES.get()
            if notes and isinstance(output, dict):
                output = {**output, "workbench_notes": list(notes)}
            if definition.max_output_budget is not None:
                output = _bounded_tool_output(output, definition.max_output_budget)
                if output is _OVER_BUDGET:
                    return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                                      error="tool_output_budget_exceeded",
                                      error_details=[{"message": "tool output could not be projected within the declared budget"}])
            return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=True, output=output)
        except AnalysisLoopSelectionError as exc:
            budget = 8000 if definition.max_output_budget is None else min(8000, definition.max_output_budget)
            output = _bounded_tool_output({"status": "needs_target_decision", "executed": False,
                "code": exc.code, "recovery": exc.details["recovery"]}, budget)
            if output is _OVER_BUDGET:
                output = None
            return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False, output=output,
                error=exc.code, error_details=[{"message": str(exc)[:MAX_VALIDATION_MESSAGE_CHARS]}])
        except ToolVisibleError as exc:
            from ..refusals import refusal_fix

            return ToolResult(
                tool_call_id=call_id,
                tool_id=tool_id,
                ok=False,
                error=exc.code if isinstance(exc, ToolPermissionError) else type(exc).__name__,
                error_details=[{**_input_fault_detail(str(exc)), **refusal_fix(exc)}],
            )
        except Exception as exc:
            return self._execution_failure(exc, tool_id, call_id, session_id, submitted, arguments, reader_schema)

    async def _dispatch(self, definition, arguments, context):
        if definition.side_effect == "none":
            def checked_read():
                if self._read_guard is not None:
                    self._read_guard(definition.tool_id, arguments, context)
                return definition.handler(arguments, context)

            output = await asyncio.to_thread(checked_read)
        else:
            output = definition.handler(arguments, context)
        return await output if inspect.isawaitable(output) else output

    @staticmethod
    def _execution_failure(exc, tool_id, call_id, session_id, submitted, arguments, reader_schema):
        input_fault = _is_agent_input_fault(exc)
        error_id = None
        details = None
        if input_fault:
            from ..refusals import refusal_fix

            detail = {**_input_fault_detail(str(exc), operation_arguments=submitted if tool_id == "run_operation" else None,
                                            workflow_reader_available=reader_schema is not None), **refusal_fix(exc)}
            details = [detail]
            if ("rejected_step_operation_id" in detail and isinstance(submitted, dict)
                    and submitted.get("operation_id") == "operation.multi_step"):
                from .refusal_workflow import explain_workflow_envelope

                explain_workflow_envelope(arguments, details, reader_schema)
        else:
            error_id = hashlib.sha256(json.dumps([
                "workbench.agent.tool-error.v1", session_id, call_id, tool_id,
            ], separators=(",", ":")).encode()).hexdigest()
            call_sha256 = hashlib.sha256(json.dumps([
                "workbench.agent.tool-call.v1", tool_id, submitted,
            ], separators=(",", ":"), default=str).encode()).hexdigest()
            logging.getLogger(__name__).exception(
                "Unexpected tool failure; error_id=%s site=%s call_sha256=%s",
                error_id, _error_site(exc), call_sha256,
                extra={"error_id": error_id, "tool_id": tool_id, "call_sha256": call_sha256,
                       "error_site": _error_site(exc), "error_class": type(exc).__name__,
                       "tool_call_id": call_id, "session_id": session_id},
            )
        return ToolResult(
            tool_call_id=call_id,
            tool_id=tool_id,
            ok=False,
            error=type(exc).__name__,
            error_details=details,
            error_id=error_id,
        )
