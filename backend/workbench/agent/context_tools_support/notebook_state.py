"""Bounded plan metadata, separate from committed workflow result receipts."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..notebook.store import NotebookStore
from ..tools import ToolContext, ToolDefinition, ToolVisibleError


def _option_summary(revision: Any) -> dict[str, Any]:
    """What the person is comparing, without the executable payload."""
    summary = {}
    for field in ("rationale", "assumptions", "risk_level", "rank"):
        value = getattr(revision, field, None)
        if isinstance(value, int):
            summary[field] = value
        elif isinstance(value, str) and value:
            summary[field] = value[:600]
        elif isinstance(value, (list, tuple)) and value:
            summary[field] = [str(item)[:200] for item in value[:6]]
    return summary


def read_notebook_state(project_root: Path, notebook_id: str) -> dict[str, Any]:
    if not isinstance(notebook_id, str) or not re.fullmatch(r"nb_[A-Za-z0-9_-]{1,160}", notebook_id):
        raise ToolVisibleError("Use notebook_id from the selected Notebook (nb_ followed by letters, numbers, "
                               "underscores or hyphens). If only a draft is selected, select a Notebook first.")
    root = project_root.resolve()
    directory = root / "notebooks" / notebook_id
    # Never follow persisted links out of the explicitly scoped project.
    if not directory.resolve().is_relative_to(root):
        raise ValueError("Notebook is outside the project scope")
    for path in [directory / "notebook.jsonl", *(directory / "options").glob("*.jsonl")]:
        if not path.resolve().is_relative_to(root):
            raise ValueError("Notebook record is outside the project scope")
    store = NotebookStore(root, create=False)
    notebook = store.get_notebook(notebook_id)
    identifiers = store.option_ids(notebook_id)
    options = []
    for identifier in identifiers[:16]:
        option = store.read_option(notebook_id, identifier)
        options.append({
            "option_id": option.option_id,
            "revision": option.current_revision.option_revision,
            "lifecycle_status": option.lifecycle_status,
            **_option_summary(option.current_revision),
        })
    return {
        "notebook_id": notebook.notebook_id,
        "active_head_run_id": notebook.active_head_run_id,
        "focused_run_id": notebook.focused_run_id,
        "last_attempt_run_id": notebook.last_attempt_run_id,
        "option_count": len(identifiers),
        "options": options,
        "options_omitted": max(0, len(identifiers) - len(options)),
        "execution_authorized": False,
        "execution_note": "Metadata is not execution approval. Validate the current revision and obtain confirmation before execution.",
        "omitted_sections": ["raw_rows", "proposal_payloads", "private_memory"],
    }


def notebook_state_tool(project_root: Path, *, session_id: str) -> ToolDefinition:
    def inspect(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        if context.session_id != session_id:
            raise ValueError("Tool session is outside the registered project scope")
        return read_notebook_state(project_root, arguments.get("notebook_id"))

    return ToolDefinition(
        tool_id="inspect_notebook_state", version="v1",
        description="Read plan options and lifecycle status using the selected Notebook's nb_ notebook_id. Workflow result receipts alone cannot establish whether plans exist. Does not authorize execution.",
        input_schema={"type": "object", "properties": {"notebook_id": {"type": "string"}},
                      "additionalProperties": False},
        model_schema={"type": "object", "required": ["notebook_id"], "properties": {
            "notebook_id": {"type": "string", "pattern": "^nb_[A-Za-z0-9_-]{1,160}$"},
        }, "additionalProperties": False},
        side_effect="none", scope_requirements=("project",),
        max_output_budget=8192, handler=inspect,
    )
