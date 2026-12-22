"""Workflow steps written one per line, read into the same declared step objects.

A line is ``<step_id>: <operation_id> field=value ...``. Two words are not spec fields: ``after`` lists
the steps it depends on, and ``from`` names the step whose produced dataset it reads. A dotted field
fills a nested object (``model_options.group=arm``). Each value is typed by the step's declared field
schema: a list field takes comma-separated items, a number, integer or boolean field takes that literal,
and any value starting with ``[``, ``{`` or ``"`` is read as JSON. A field whose contract declares no type takes
only JSON or one of its declared enum values; an undeclared field stays text for validation to refuse. The result passes the same validation,
permissions and approval as steps sent as objects; nothing is guessed: a value that does not fit its
declared type is refused.

Python, not native: it reads a request of a few hundred characters once per call, off every data path.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from ..refusals import refuse
from ..contracts.common.field_semantics import read_fields, split_fields, typed_value as typed_value
from .tools import ToolVisibleError

from ..contracts.workflow.registry import STEP_LINE_FORM

_HEADER = re.compile(r"^\s*([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*:\s*(\S+)\s*(.*)$")


def is_step_lines(value: Any) -> bool:
    """Text that is not JSON: the line form."""
    return isinstance(value, str) and bool(value.strip()) and value.lstrip()[:1] not in {"{", "["}


def step_spec_schema(operation_id: str) -> dict[str, Any] | None:
    from ..research_orchestration import family_step_contract, family_steps
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    if operation_id in WORKFLOW_STEP_SPEC_CONTRACTS:
        return WORKFLOW_STEP_SPEC_CONTRACTS[operation_id].to_schema()
    if operation_id in family_steps():
        return family_step_contract(operation_id)["spec_schema"]
    return None


def _contract_read(operation_id: str | None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"operation_id": "operation.multi_step"}
    if operation_id:
        arguments["step_operation_ids"] = [operation_id]
    return {"tool_id": "inspect_operation_contract", "arguments": arguments}


def read_step_lines(text: str) -> dict[str, Any]:
    """The line form as ``{"steps": [...]}``; a line that cannot be read is refused with the contract to read."""
    steps = []
    for number, line in enumerate((line for line in text.splitlines() if line.strip()), 1):
        header = _HEADER.match(line)
        if header is None:
            raise refuse(ToolVisibleError, f"changes line {number} is not '<step_id>: <operation_id> field=value ...'. "
                         "Nothing ran.", next_call=_contract_read(None))
        step_id, operation_id, rest = header.groups()
        schema = step_spec_schema(operation_id)
        if schema is None:
            from .workflow_contracts import workflow_step_operations
            from ..research_orchestration import family_steps

            known = sorted({*workflow_step_operations(), *family_steps()})
            raise refuse(ToolVisibleError, f"changes line {number}: {operation_id} is not a workflow step; choices are "
                         "the closest step names. Nothing ran.", field=f"changes line {number} operation_id",
                         choices=difflib.get_close_matches(operation_id, known, n=8, cutoff=0))
        tokens = split_fields(rest)
        after = [token for token in tokens if token.startswith("after=")]
        source = [token for token in tokens if token.startswith("from=")]
        try:
            spec = read_fields([token for token in tokens if token not in after and token not in source], schema)
            if len(source) > 1 or (source and "source" in spec):
                raise ValueError("give one source: from=<step> or source=..., once")
        except ValueError as exc:
            raise refuse(ToolVisibleError, f"changes line {number} ({step_id}): {exc}. Nothing ran.",
                         next_call=_contract_read(operation_id)) from exc
        step: dict[str, Any] = {"step_id": step_id, "operation_id": operation_id, "spec": spec}
        if after:
            step["depends_on"] = [item for token in after for item in token[6:].split(",") if item]
        if source:
            step["spec"]["source"] = {"from_step": source[-1][5:], "output": "produced_dataset"}
        steps.append(step)
    return {"steps": steps}


def with_step_lines(arguments: dict[str, Any]) -> dict[str, Any]:
    """A workflow request whose changes arrived in the line form, with the steps those lines declare."""
    from .tools import tool_note

    if (not isinstance(arguments, dict) or not is_step_lines(arguments.get("changes"))
            or arguments.get("operation_id", "operation.multi_step") != "operation.multi_step"):
        return arguments
    changes = read_step_lines(arguments["changes"])
    tool_note(f"changes read from {len(changes['steps'])} step line(s).")
    return {**arguments, "changes": changes}
