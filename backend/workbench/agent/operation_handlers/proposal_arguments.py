"""Normalize proposal intent against server-owned source and model contracts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...refusals import refuse
from ..tools import ToolVisibleError


def _overrides_from_proposal_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """Translate proposal old/new evidence into the rerun wire payload."""

    return {
        key: value["new"]
        if (
            key != "model_options"
            and isinstance(value, dict)
            and {"old", "new"}.issubset(value)
        )
        else value
        for key, value in changes.items()
    }


def run_without_model_message(operation_id: str, run_id: str) -> str:
    """Why a run-wide edit cannot be recorded on a run with neither a model nor reproducible data.

    Panel qr55-ask-4684a355: told to fit a model first, the Agent fitted four models only to record a
    measurement level it had already read. A run with only imported data records the edit from its data.
    """

    return (f"{operation_id} is recorded as a new run of {run_id}, from its model or from its imported data, and "
            "this run has neither a model nor data its saved request can reproduce; the Variable view refuses it "
            "too. Go on without the edit: a measurement level, label or missing code is not needed to read, "
            "tabulate or test the column, and do not fit a model only to record it.")


def _require_editable_rerun_target(
    run_root: Path, run_id: str, arguments: dict[str, Any], source=None
) -> None:
    """Restrict a rerun or a metadata edit to its actual executable targets."""
    from ...services.rerun_service import RerunSource, editable_rerun_nodes, metadata_record_nodes

    node_ref = (arguments.get("target") or {}).get("node_ref")
    if not isinstance(node_ref, str) or not node_ref:
        return
    operation_id = str(arguments.get("operation_id") or "model.rerun")
    run_wide = operation_id != "model.rerun"
    project = run_root.parent.parent
    source = source or RerunSource(project, run_id)
    try:
        candidates = (metadata_record_nodes if run_wide else editable_rerun_nodes)(project, run_id, source)
    except (ValueError, OSError, RuntimeError) as exc:
        raise refuse(ToolVisibleError, "MODEL_RERUN_SOURCE_UNAVAILABLE: Cannot read editable targets.",
                     decide="Restore the source graph and its manifest before making an edit.") from exc
    if node_ref in candidates:
        return
    if run_wide and not candidates:
        raise refuse(ToolVisibleError, "RUN_HAS_NO_EDITABLE_NODE: " + run_without_model_message(operation_id, run_id),
                     decide="Continue without the unavailable edit.")
    if run_wide:
        raise refuse(ToolVisibleError,
            f"RUN_EDIT_TARGET_NOT_RECORDABLE: {operation_id} applies to the whole run {run_id} and is recorded "
            f"from {' or '.join(candidates)}; target that node, not {node_ref}.",
            field="target.node_ref", choices=candidates)
    raise refuse(ToolVisibleError,
        f"MODEL_RERUN_TARGET_NOT_EDITABLE: {node_ref} cannot be rerun. {operation_id} "
        "edits a model node; target "
        + (", ".join(candidates) if candidates else "a model node")
        + ". Labels and missing codes declared there apply to the whole run.",
        field="target.node_ref", **({"choices": candidates} if candidates else {"decide": "Choose a rerunnable model."}))


def _canonicalize_data_columns_cast_arguments(
    arguments: dict[str, Any],
    *,
    project_root: Path | None,
) -> dict[str, Any]:
    """Bind the backend facts a model must never supply for a data cast.

    The model contributes the intent — which run, which node, which columns
    become which dtype. Everything else is a fact only the backend can
    state truthfully:

      * `artifact_id` — the durable identity of the data behind the node.
        A model naming it could aim a confirmed operation at data the user
        never selected.
      * `context_fingerprint` — this is the *preview* fingerprint, and the
        preview is computed here, from the real data. The live smoke showed
        a model inventing a fingerprint; execution rejected it, which is
        correct but useless. Binding it means a confirmable proposal is an
        executable one.

    `preview_project_root` must be resolvable; without it (pure contract
    tests) the arguments pass through unchanged and execution still
    revalidates.
    """

    if project_root is None:
        return arguments
    from ...data_operations import preview_data_columns_cast
    from ...data_operations.graph import locate_source
    from ...data_operations.specs import cast_spec
    from ...research_contracts import same_request

    target = dict(arguments.get("target") or {})
    run, node = target.get("run_id"), target.get("node_ref")
    if not all(isinstance(key, str) and key.strip() for key in (run, node)):
        return arguments
    try:
        _, _, _, source, _ = locate_source(project_root, run, node)
        target["artifact_id"] = source["artifact_id"]
        spec = cast_spec("data.columns.cast", target)
        changes = spec.changes()
        supplied = arguments.get("changes", {})
        if not isinstance(supplied, dict) or not same_request({**changes, **supplied}, changes):
            return arguments
        preview = preview_data_columns_cast(project_root, spec)
    except (KeyError, TypeError, ValueError):
        return arguments
    preconditions = dict(arguments.get("preconditions") or {})
    preconditions.update(context_version="data-columns-cast.v1", context_fingerprint=preview.fingerprint,
                         active_head_run_id=run, owner_resolution="typed_data_node")
    return {**arguments, "target": {**target, **changes}, "preconditions": preconditions, "changes": changes}


def _canonicalize_workflow_arguments(
    arguments: dict[str, Any],
    *,
    project_root: Path | None,
) -> dict[str, Any]:
    """Bind a workflow proposal to the artifact owned by its source node.

    The Agent may identify the selected node, but it must not choose the
    durable artifact identity behind that node. The workflow executor
    resolves the same ownership witness again at confirmation; binding it
    here keeps a valid proposal executable instead of persisting a node
    hash copied from the graph projection as ``artifact_id``.
    """

    target = dict(arguments.get("target") or {})
    # Node identity the backend binds; a copied value is dropped, never trusted.
    if {"node_hash", "forest_node_key"} & set(target):
        for field in ("node_hash", "forest_node_key"):
            target.pop(field, None)
        arguments = {**arguments, "target": target}
    if project_root is None:
        return arguments
    run_id = str(target.get("run_id") or "")
    node_ref = str(target.get("node_ref") or "")
    if not run_id or not node_ref:
        return arguments
    from ...data_operations import (
        DataColumnCastValidationError,
        resolve_data_column_cast_context,
    )

    if (bound := _workflow_dataset_node(project_root, run_id, node_ref)) != node_ref:
        node_ref = target["node_ref"] = bound
        arguments = {**arguments, "target": target}
    try:
        context = resolve_data_column_cast_context(
            project_root,
            source_run_id=run_id,
            source_node_id=node_ref,
        )
    except (DataColumnCastValidationError, KeyError, TypeError, ValueError):
        # Leave malformed intent to the typed operation validator, which
        # owns the user-visible error vocabulary.
        return arguments
    target["artifact_id"] = str(context["source_artifact_id"])
    return {**arguments, "target": target}


def _workflow_dataset_node(project_root: Path, run_id: str, node_ref: str) -> str:
    """The dataset node a workflow runs on, when the Agent named the model it inspected.

    A workflow reads a dataset stage. Agents target the node they were looking
    at, often ``model:ols_1``; that proposal used to be admitted and then fail
    at confirmation (free-route round, 2026-10-22: six confirmations, none
    ran). The model's one input dataset is a lineage fact, so it is bound with
    a note; any other non-dataset node is refused here, naming the choices.
    """

    from ...graph_model import NodeKind
    from ...lineage.model_inputs import input_datasets
    from ..tools import tool_note

    lineage = input_datasets(project_root, run_id, node_ref)
    if lineage is None or lineage[0] == NodeKind.DATASET_STAGE:
        return node_ref
    kind, inputs, datasets = lineage
    if kind == NodeKind.MODEL and len(inputs) == 1:
        tool_note(f"operation.multi_step runs on a dataset node: target.node_ref {node_ref} was bound to "
                  f"{inputs[0]}, the dataset {node_ref} was fitted on.")
        return inputs[0]
    raise ToolVisibleError(
        f"WORKFLOW_SOURCE_NOT_DATASET: operation.multi_step target.node_ref must be a dataset node of run "
        f"{run_id}, not {node_ref}. Dataset nodes in this run: {', '.join(datasets) or 'none'}."
    )


def _clustered_analysis_loop_intent(arguments: dict[str, Any], source=None) -> str | None:
    """Resolve explicit covariance edits before choosing the proposal contract."""
    from ...api_errors import WorkbenchAPIError

    changes = arguments.get("changes")
    if not isinstance(changes, dict):
        return None
    patch = _overrides_from_proposal_changes(changes)
    options = patch.get("model_options")
    nested = options.get("covariance") if isinstance(options, dict) else None
    if "clustered" not in (patch.get("covariance"), nested):
        return None
    saved = None
    if source:
        try:
            eligible, saved = source.cluster_review(patch)
        except (OSError, TypeError, ValueError, WorkbenchAPIError) as exc:
            raise refuse(ToolVisibleError, "MODEL_RERUN_SOURCE_UNAVAILABLE: Check the saved source and model_options.",
                         decide="Review a valid source before changing its cluster column.") from exc
        if not eligible:
            return None
    fields = {"covariance", "entity_col", "cluster_variable"}
    if options == {"covariance": "clustered"}:
        fields.add("model_options")
    cluster = patch.get("cluster_variable", patch.get("entity_col", saved))
    if (type(cluster) is not str or not cluster or set(patch) - fields
            or patch.get("covariance", "clustered") != "clustered" or patch.get("entity_col", cluster) != cluster):
        raise refuse(ToolVisibleError, "For a clustered rerun, specify only covariance and one exact cluster column in entity_col.",
                     decide="Choose one source column and review any other edits separately.")
    return cluster


def _precheck_model_options(
    *, owner_run_id: str, changes: Any, context_provider: Any, source=None
) -> None:
    """Check the complete edit with the same options and source as execution."""
    if not isinstance(changes, dict):
        return
    patch = changes.get("model_options")
    if not isinstance(patch, dict) or not patch:
        return
    project = getattr(context_provider, "project_root", None)
    if project is None:
        return

    from ...api_errors import WorkbenchAPIError
    from ...model_options import ModelOptionsError
    from ...services.rerun_service import RerunSource
    from ...services.run_service import merge_form_overrides

    try:
        inputs = (source or RerunSource(project, owner_run_id)).inputs
    except (OSError, TypeError, ValueError, WorkbenchAPIError) as exc:
        raise refuse(ToolVisibleError, "MODEL_RERUN_SOURCE_UNAVAILABLE: Cannot read the saved rerun inputs.",
                     decide="Restore the submitted form or select another model.") from exc
    try:
        merge_form_overrides(inputs["form"], _overrides_from_proposal_changes(changes))
    except ModelOptionsError as exc:
        _reject_model_options(exc, patch)


def _reject_model_options(exc, patch):
    code = exc.code
    if (code == "PANEL_MODEL_OPTIONS_UNKNOWN_FIELD" and "time_effects" in patch
            and str(exc).endswith("unsupported field(s): time_effects")):
        raise ToolVisibleError(
            f"{code}: arguments.changes.model_options.time_effects is unsupported. Read "
            "inspect_operation_contract for model.rerun on this model. If the requested effect "
            "cannot be expressed, report that limitation before changing the specification."
        ) from exc
    if code == "MODEL_OPTIONS_UNSUPPORTED":
        raise ToolVisibleError(
            "MODEL_OPTIONS_UNSUPPORTED: this family accepts no model_options. For common inputs use the exact "
            "editable_schema fields. Disclose unsupported settings or choose a supported alternative under "
            "the same permissions."
        ) from exc
    hint = (
        " The source run chose its model automatically: also set changes.model_type to the "
        "executed family (for example \"ols\") as a plain string."
        if code == "MODEL_OPTIONS_EXPLICIT_MODEL_REQUIRED" else ""
    )
    raise ToolVisibleError(
        f"model_options rejected by the model pack ({code}): {exc}.{hint} "
        "Fix the patch against the contract's option_vocabulary and "
        "cross_field_rules, then propose again."
    ) from exc
