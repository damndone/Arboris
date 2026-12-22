"""Bounded plan metadata, separate from committed workflow result receipts."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..bounds import head
from ..context_compiler import FRESHNESS_DEPENDENCY_LABELS
from ...notebook.errors import NotebookOptionError
from ...notebook.store import NotebookStore, current_batch_id
from ..tools import ToolContext, ToolDefinition


def _option_summary(revision: Any) -> dict[str, Any]:
    """What the person is comparing, without the executable payload."""
    summary = {}
    for field in ("rationale", "assumptions", "risk_level", "rank"):
        value = getattr(revision, field, None)
        if isinstance(value, int):
            summary[field] = value
        elif isinstance(value, str) and value:
            summary[field] = str(value)[:600]
        elif isinstance(value, (list, tuple)) and value:
            shown, unlisted = head(value, 6)
            summary[field] = [str(item)[:200] for item in shown]
            if unlisted:
                summary[f"{field}_omitted"] = unlisted
    return summary


def _freshness(service: Any, notebook_id: str) -> tuple[Any, dict[str, Any], str | None]:
    """Read-time freshness of every option against the current context, as the Notebook panel reads it."""
    try:
        context = service.compile_context(notebook_id)
        views = service.list_options(notebook_id, context=context)
    except (NotebookOptionError, ValueError, OSError, KeyError) as exc:
        return None, {}, f"{type(exc).__name__}: {exc}"[:300]
    return context, {view.current_revision.option_id: view for view in views}, None


def read_notebook_state(project_root: Path, notebook_id: str, notebook_service: Any = None) -> dict[str, Any]:
    if not re.fullmatch(r"nb_[A-Za-z0-9_-]{1,160}", notebook_id):
        raise ValueError("Invalid notebook identifier")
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
    stored = [store.read_option(notebook_id, identifier) for identifier in identifiers]
    revisions = [option.current_revision for option in stored]
    batch = current_batch_id(revisions)
    freshness_unknown = None
    views: dict[str, Any] = {}
    context = None
    if stored:
        from ...notebook import NotebookService
        service = notebook_service or NotebookService(root)
        context, views, freshness_unknown = _freshness(service, notebook_id)
    labels = FRESHNESS_DEPENDENCY_LABELS["en"]
    newest_in_batch: dict[str, str] = {}
    for revision in revisions:
        newest_in_batch[revision.batch_id] = max(newest_in_batch.get(revision.batch_id, ""), revision.created_at)
    batch_order = {batch_id: index for index, batch_id in
                   enumerate(sorted(newest_in_batch, key=lambda batch_id: newest_in_batch[batch_id], reverse=True))}
    ordered = sorted(stored, key=lambda option: (batch_order[option.current_revision.batch_id],
                                                 option.current_revision.rank))
    shown, unlisted = head(ordered, 16)
    options = []
    for option in shown:
        view = views.get(option.option_id)
        entry = {
            "option_id": option.option_id,
            "revision": option.current_revision.option_revision,
            "lifecycle_status": view.lifecycle_status if view is not None else option.lifecycle_status,
            "batch_id": option.current_revision.batch_id,
            "current_batch": option.current_revision.batch_id == batch,
            "freshness_status": (view.freshness_status or "unknown") if view is not None else "unknown",
            **_option_summary(option.current_revision),
        }
        if entry["freshness_status"] == "stale":
            changed = service.stale_dependencies(notebook_id, option.option_id, context=context)
            entry["changed_dependencies"] = None if changed is None else [labels.get(name, name) for name in changed]
        options.append(entry)
    return {
        "notebook_id": notebook.notebook_id,
        "active_head_run_id": notebook.active_head_run_id,
        "focused_run_id": notebook.focused_run_id,
        "last_attempt_run_id": notebook.last_attempt_run_id,
        "option_count": len(identifiers),
        "current_batch_id": batch,
        "options": options,
        "options_omitted": unlisted,
        **({"freshness_unknown": freshness_unknown} if freshness_unknown else {}),
        "execution_authorized": False,
        "execution_note": "Metadata is not execution approval. Validate the current revision and obtain confirmation before execution.",
        "omitted_sections": ["raw_rows", "proposal_payloads", "private_memory"],
    }


def notebook_state_tool(project_root: Path, *, session_id: str, notebook_service: Any = None) -> ToolDefinition:
    def inspect(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        if context.session_id != session_id:
            raise ValueError("Tool session is outside the registered project scope")
        return read_notebook_state(project_root, arguments["notebook_id"], notebook_service)

    return ToolDefinition(
        tool_id="inspect_notebook_state", version="v1",
        description="Read a named Notebook's plan options, current batch first: revision, lifecycle status, batch and read-time freshness (what changed when stale). Only a fresh option can run; a stale one needs a recheck or a new plan. Workflow result receipts alone cannot establish whether plans exist. Does not authorize execution.",
        input_schema={"type": "object", "required": ["notebook_id"], "properties": {
            "notebook_id": {"type": "string", "pattern": "^nb_[A-Za-z0-9_-]{1,160}$"},
        }, "additionalProperties": False},
        side_effect="none", scope_requirements=("project",),
        max_output_budget=8192, handler=inspect,
    )
