"""Workflow results: bounded read-only context projection."""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any
from ..context_compiler import registered_artifact_suffix, resolve_registered_artifact
from ..fit_attention import FIELD as ATTENTION_FIELD, fit_attention
from ..operations import OperationRecord, OperationRecordStore
from ..operation_outcome import produced_run
from .result_selection import MAX_VALUES, item_fields, omitted, select_items
from ...jsonl_store import read_jsonl
from ..bounds import Cut, head
from ..tools import ToolVisibleError
from .requests import (
    InspectCompletedOperationsRequest,
    InspectNotebookWorkflowResultsRequest,
    InspectOperationArtifactRequest,
    InspectProjectNotebookWorkflowResultsRequest,
    SHOW_ROWS_MAX_LIMIT,
    _PROJECT_RUN_ID_RE,
)
from .summaries import (
    _bounded_completed_operation,
    _bounded_node,
    _operation_artifact_ids,
    _operation_artifact_source,
    _operation_model_branch_view,
    _public_operation_artifact_result,
    _resolve_verified_registered_artifact,
)

#: Fitted branches and terms per branch whose estimates go out with an executed workflow's
#: results; the rest are named and stay readable with inspect_project_model_coefficients.
ESTIMATED_BRANCHES = 4
ESTIMATED_TERMS = 16
FIELDS_NAMED = 8


def _resolve_operation_artifact(project_root: Path, record: OperationRecord, artifact_id: str) -> tuple[str, str, Any]:
    """Preserve local reads; admit child reads only through the recorded branch."""

    run_id = str(record.target.get("run_id") or "")
    artifact = resolve_registered_artifact(project_root / "runs" / run_id, artifact_id)
    if artifact is not None:
        return run_id, artifact_id, artifact
    source = _operation_artifact_source(record, artifact_id)
    if source is None:
        return run_id, artifact_id, None
    source_run_id, registered_id = source
    run_root = project_root / "runs" / source_run_id
    # Genesis also emits datasets and figures. Do not load those files just
    # to discover they cannot be projected as JSON evidence.
    if registered_artifact_suffix(run_root, registered_id) != ".json":
        return source_run_id, registered_id, None
    artifact = resolve_registered_artifact(run_root, registered_id)
    if artifact is not None:
        verified = _resolve_verified_registered_artifact(run_root, artifact_id=registered_id, expected_type=artifact[0])
        if verified is None:
            artifact = None
        else:
            payload, sha256 = verified
            artifact = artifact[0], sha256, payload
    return source_run_id, registered_id, artifact


def _notebook_source_runs_by_revision(
    records: list[dict[str, Any]],
) -> dict[str, str]:
    """Recover server-recorded source runs without trusting a caller value."""

    source_runs: dict[str, str] = {}
    for record in records:
        if record.get("record_type") != "revision":
            continue
        revision = _notebook_option_revision_key(record.get("option_revision"))
        proposal = record.get("typed_proposal")
        target = proposal.get("target") if isinstance(proposal, dict) else None
        source_run_id = target.get("run_id") if isinstance(target, dict) else None
        if revision is None or not isinstance(source_run_id, str):
            continue
        if _PROJECT_RUN_ID_RE.fullmatch(source_run_id):
            source_runs[revision] = source_run_id
    return source_runs


def _committed_notebook_workflow_receipt(
    record: dict[str, Any],
) -> dict[str, Any] | None:
    """Validate the minimal receipt shape needed for bounded read-only evidence."""

    if (
        record.get("record_type") != "execution_result"
        or record.get("execution_status") != "succeeded"
        or record.get("committed") is not True
    ):
        return None
    option_revision = _notebook_option_revision_key(record.get("option_revision"))
    execution = record.get("workflow_execution")
    if option_revision is None or not isinstance(execution, dict):
        return None
    workflow_id = execution.get("workflow_id")
    plan_fingerprint = execution.get("plan_fingerprint")
    if (
        not isinstance(workflow_id, str)
        or not workflow_id
        or len(workflow_id) > 300
        or not isinstance(plan_fingerprint, str)
        or not plan_fingerprint
        or len(plan_fingerprint) > 300
        or execution.get("status") != "completed"
    ):
        return None
    raw_branches = execution.get("branch_runs")
    if not isinstance(raw_branches, list) or not raw_branches:
        return None
    branch_runs: list[dict[str, str]] = []
    for branch in raw_branches:
        if not isinstance(branch, dict):
            return None
        branch_id = branch.get("branch_id")
        run_id = branch.get("run_id")
        if (
            not isinstance(branch_id, str)
            or not branch_id
            or len(branch_id) > 300
            or not isinstance(run_id, str)
            or _PROJECT_RUN_ID_RE.fullmatch(run_id) is None
        ):
            return None
        branch_runs.append({"branch_id": branch_id, "run_id": run_id})
    raw_artifact_ids = execution.get("post_estimation_artifact_ids")
    if not isinstance(raw_artifact_ids, list):
        return None
    artifact_ids = [
        artifact_id
        for artifact_id in raw_artifact_ids
        if isinstance(artifact_id, str) and artifact_id and len(artifact_id) <= 500
    ]
    if len(artifact_ids) != len(raw_artifact_ids):
        return None
    return {
        "option_revision": option_revision,
        "workflow_id": workflow_id,
        "plan_fingerprint": plan_fingerprint,
        "branch_runs": branch_runs,
        "post_estimation_artifact_ids": list(dict.fromkeys(artifact_ids)),
    }


def _notebook_option_revision_key(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return str(int(value))
    return None



RECORD_ID_SHAPE = re.compile(r"oprec_[0-9a-f]{24}")
RUN_ID_SHAPE = re.compile(r"\d{8}_\d{6}_\d{6}_[0-9a-f]{8}")
ENTRY_ID_SHAPE = re.compile(r"[0-9a-f]{32}")
DIGEST_SHAPE = re.compile(r"[0-9a-f]{64}")


def reader_for_requested_id(requested: str, artifact_id: str = "") -> str:
    """The read that matches the shape of the id a caller sent; it depends on the request alone, never on records.

    A result_ref is a conversation entry id and a digest joined by a dot, so its two halves sent as
    operation_record_id and artifact_id name that reference exactly."""
    if ENTRY_ID_SHAPE.fullmatch(requested) and DIGEST_SHAPE.fullmatch(artifact_id or ""):
        reference = json.dumps(f"{requested}.{artifact_id}")
        return (f" {requested} and {artifact_id} are the two halves of the result_ref {reference} from this "
                f"conversation, not an operation: read it with inspect_request_details(references=[{reference}]).")
    if RECORD_ID_SHAPE.fullmatch(requested):
        return " Use an operation_record_id that inspect_completed_operations lists for this node."
    if RUN_ID_SHAPE.fullmatch(requested):
        return (f" {requested} is a run id, not an operation record id: read that run with "
                f"read_reports(run_id={json.dumps(requested)}).")
    if ":" in requested:
        return (f" {requested} is a node id, not an operation record id: read it with inspect_result_summary "
                f"(owner_run_id is its run, op_node_id={json.dumps(requested)}).")
    return " Use an operation_record_id that inspect_completed_operations lists for this node."

class WorkflowResultsMixin:
    def inspect_project_notebook_workflow_results(
        self,
        request: InspectProjectNotebookWorkflowResultsRequest,
    ) -> dict[str, Any]:
        """Read committed workflow receipts for named, visible project runs."""

        workflows: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for run_id in sorted(set(request.run_ids)):
            self._project_run_root(run_id)
            for workflow in self._notebook_workflow_results_for_run(run_id):
                workflow_id = workflow.get("workflow_id")
                plan_fingerprint = workflow.get("plan_fingerprint")
                if not isinstance(workflow_id, str) or not isinstance(plan_fingerprint, str):
                    continue
                key = (workflow_id, plan_fingerprint)
                if key in seen:
                    continue
                seen.add(key)
                workflows.append(workflow)
        workflows.sort(
            key=lambda workflow: (
                str(workflow.get("workflow_id") or ""),
                str(workflow.get("plan_fingerprint") or ""),
            )
        )
        payload: dict[str, Any] = {
            "workflows": workflows[:4],
            "omitted_sections": ["raw_artifact_payloads", "raw_rows"],
        }
        if len(workflows) > 4:
            payload["workflows_omitted"] = len(workflows) - 4
        return payload

    def inspect_completed_operations(
        self,
        request: InspectCompletedOperationsRequest,
        *,
        chain_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        """Discover completed operations only within the current Agent scope."""

        canonical, node, _manifest = self._read_node_snapshot(
            request_id=request.request_id,
            owner_run_id=request.owner_run_id,
            op_node_id=request.op_node_id,
            active_head_run_id=request.active_head_run_id,
        )
        records = self._completed_operation_records(
            owner_run_id=request.owner_run_id,
            op_node_id=request.op_node_id,
            chain_id=chain_id,
            session_id=session_id,
        )
        omitted = max(len(records) - 8, 0)
        return {
            **canonical,
            "node": _bounded_node(node),
            "completed_operations": [
                _bounded_completed_operation(record) for record in records[:8]
            ],
            "omitted_counts": (
                {"completed_operations": omitted} if omitted else {}
            ),
            "omitted_sections": ["raw_artifact_payloads"],
        }

    def _json_declared_ids(self, record: OperationRecord, declared: list[str], limit: int = 16) -> Cut:
        """The declared ids this operation can serve as JSON evidence, among the first ``limit``.

        The alternative offered to a caller whose id names a rendered report must be one a read
        can succeed on: the operation's own registered suffixes decide, not the id's spelling.
        The count of declared ids past ``limit``, which were not checked, comes with them.
        """
        local_run = str(record.target.get("run_id") or "")
        checked, unchecked = head(declared, limit)
        kept = []
        for item in checked:
            source = _operation_artifact_source(record, item)
            run_id, registered = source if source else (local_run, item)
            if registered_artifact_suffix(self.project_root / "runs" / run_id, registered) == ".json":
                kept.append(item)
        return Cut(kept, unchecked)

    def inspect_operation_artifact(
        self,
        request: InspectOperationArtifactRequest,
        *,
        chain_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        """Return one declared operation artifact through a public result view.

        The caller supplies durable ids, never a path. The permission is the record's: only a completed parent
        operation this Chain and session own is read. Where it ran is the record's own target, so the caller
        does not have to repeat it; a record id alone, or an artifact id that one owned record declares, names it.
        Coordinates the caller gives that differ from the record's are noted and the record's are used.
        """

        record = self._owned_record_for(request, chain_id=chain_id, session_id=session_id)
        owner_run_id = str(record.target.get("run_id") or "")
        op_node_id = str(record.target.get("node_ref") or "")
        recorded = {"run_id": owner_run_id, "node_id": op_node_id}
        given = {"run_id": request.owner_run_id, "node_id": request.op_node_id}
        differing = {key: value for key, value in given.items() if value and value != recorded[key]}
        if differing:
            from ..tools import tool_note
            tool_note(f"operation {record.record_id} ran on node {op_node_id} of run {owner_run_id}; read it there "
                      f"(given {json.dumps(differing, ensure_ascii=False)}).")
        if request.active_head_run_id:
            read_head = self._tool_read_head(chain_id, session_id, {"owner_run_id": owner_run_id,
                                                                    "active_head_run_id": request.active_head_run_id})
        else:
            try:
                read_head = self._tool_read_head(chain_id, session_id, {"owner_run_id": owner_run_id})
            except ToolVisibleError:
                read_head = owner_run_id
        canonical, node, _manifest = self._read_node_snapshot(
            request_id=request.request_id,
            owner_run_id=owner_run_id,
            op_node_id=op_node_id,
            active_head_run_id=read_head,
        )
        request = dataclasses.replace(request, owner_run_id=owner_run_id, op_node_id=op_node_id)
        declared_artifacts = _operation_artifact_ids(record)
        allowed_artifacts = set(declared_artifacts)
        artifact_id = request.artifact_id
        if artifact_id not in allowed_artifacts:
            # A bare id naming exactly one declared artifact (13 refusals, NVIDIA rounds).
            matches = [item for item in declared_artifacts if str(item).endswith(":" + artifact_id)]
            if len(matches) == 1:
                from ..tools import tool_note
                artifact_id = matches[0]
                tool_note(f"artifact {request.artifact_id} is {artifact_id} of this operation; read that.")
                # Everything downstream, including the evidence reference, names the exact id.
                request = dataclasses.replace(request, artifact_id=artifact_id)
        produced = produced_run(record.to_dict())
        if artifact_id not in allowed_artifacts and not declared_artifacts and produced:
            raise ToolVisibleError(
                f"OPERATION_ARTIFACT_NOT_DECLARED: this operation declares no artifacts; its result is the new run "
                f"{produced}. Read it with read_reports(run_id={json.dumps(produced)}), or inspect_result_summary "
                f"with run_id={json.dumps(produced)}."
            )
        if artifact_id not in allowed_artifacts:
            shown_ids, more_ids = head(declared_artifacts, 16)
            raise ToolVisibleError(
                "OPERATION_ARTIFACT_NOT_DECLARED: the artifact was not emitted "
                "by this completed operation. Do not remove a run prefix or guess a replacement. "
                "Use an exact artifact_id returned by inspect_completed_operations. "
                "Declared ids: " + json.dumps(shown_ids, ensure_ascii=False)[:2400]
                + (f" and {more_ids} more" if more_ids else "")
            )
        source_run_id, registered_id, artifact = _resolve_operation_artifact(self.project_root, record, artifact_id)
        if artifact is None:
            suffix = registered_artifact_suffix(self.project_root / "runs" / source_run_id, registered_id)
            table_node = _table_node(self.project_root, source_run_id, registered_id) if suffix == ".csv" else None
            if table_node is not None:
                raise ToolVisibleError(
                    f"OPERATION_ARTIFACT_IS_A_TABLE: this artifact is the table a data step produced, node {table_node} "
                    f"of run {source_run_id}. Read its rows with show_dataset_rows(run_id={json.dumps(source_run_id)}, "
                    f"node_id={json.dumps(table_node)}), up to {SHOW_ROWS_MAX_LIMIT} rows a call with offset for more.")
            if suffix not in {None, ".json"}:
                json_ids = self._json_declared_ids(record, declared_artifacts)
                others, more_others = head((item for item in json_ids.value if item != artifact_id), 8)
                unchecked = f"; {json_ids.omitted} more declared ids were not checked" if json_ids.omitted else ""
                instead = (json.dumps(others, ensure_ascii=False) + (f" and {more_others} more" if more_others else "")
                           + unchecked if others else
                           "this operation declared no JSON result; read the step results with inspect_result_summary"
                           + unchecked)
                raise ToolVisibleError(
                    f"OPERATION_ARTIFACT_UNAVAILABLE: this artifact is a {suffix} file (such as the workflow's "
                    "report), not a JSON result. Its numbers come from the operation's analysis steps: read "
                    f"these instead: {instead}"
                )
            raise ToolVisibleError(
                "OPERATION_ARTIFACT_UNAVAILABLE: the declared artifact is not "
                "available from its recorded run and branch binding, or its registered content could not be verified."
            )
        artifact_type, artifact_sha256, payload = artifact
        selection = None
        status = "complete"
        if request.select and isinstance(payload.get("result"), dict):
            field = str(request.select["field"])
            wanted, values_omitted = head(request.select["values"], MAX_VALUES)
            chosen, kept, of, incomparable = select_items(payload["result"], field, wanted)
            if not kept:
                visible, _ = _public_operation_artifact_result(artifact_type, payload)
                fields, more_fields = head(item_fields(visible), FIELDS_NAMED)
            if not of:
                if fields:
                    raise ToolVisibleError(
                        f"SELECT_FIELD_NOT_IN_RESULT: no list in this result has items with the field {field!r}. "
                        "Fields that name its items: " + json.dumps(fields, ensure_ascii=False)
                        + (f" and {more_fields} more" if more_fields else "")
                        + ". Read the result without select, or select one of those fields.")
                raise ToolVisibleError(
                    f"SELECT_FIELD_NOT_IN_RESULT: no selectable list field {field!r} was found. "
                    "Read the result without select.")
            payload = {**payload, "result": chosen}
            selection = {"field": field, "values": wanted, "matched": kept, "of": of,
                         **({"values_omitted": values_omitted} if values_omitted else {})}
            if incomparable:
                selection["non_scalar_or_missing"] = incomparable
                if incomparable == of:
                    selection.update(status="not_comparable", matched=None)
                    status = "selection_unavailable"
                else:
                    selection["status"] = "scalar_only"
                    status = "partial"
            elif not kept:
                selection["status"] = "no_match"
            if not kept:
                selection["guidance"] = "Read without select to check labels or use an exact scalar value."
                if fields:
                    selection["visible_fields"] = fields
            if values_omitted and status == "complete":
                status = "partial"
        public_result, omitted_sections = _public_operation_artifact_result(artifact_type, payload)
        if public_result is None:
            status = "public_result_not_available"
        elif omitted(public_result):
            if status == "complete":
                status = "partial"
            omitted_sections = [*omitted_sections, "items_omitted_for_room"]
            candidates = item_fields(public_result)
            if selection and len(selection["values"]) == 1:
                candidates = [name for name in candidates if name != selection["field"]]
            fields, more_fields = head(candidates, FIELDS_NAMED)
            if fields:
                selection = selection or {}
                selection["how_to_read_omitted_items"] = (
                    "Display limited. Match counts precede display limits. Narrow the read with the same ids and "
                    f"select {json.dumps({'field': fields[0], 'values': ['<value>']}, ensure_ascii=False)}"
                    f". Visible fields: {json.dumps(fields, ensure_ascii=False)}"
                    + (f" and {more_fields} more" if more_fields else "") + ".")
        return {
            **({"selection": selection} if selection else {}),
            **canonical,
            "node": _bounded_node(node),
            "artifact_evidence": {
                "available": public_result is not None,
                "status": status,
                "evidence_ref": {
                    "operation_record_id": record.record_id,
                    "artifact_id": request.artifact_id,
                    "artifact_type": artifact_type,
                    "sha256": artifact_sha256,
                    **({"source_run_id": source_run_id, "registered_artifact_id": registered_id}
                       if (source_run_id, registered_id) != (request.owner_run_id, request.artifact_id) else {}),
                },
                "result": public_result,
                "reason": (
                    None
                    if public_result is not None
                    else ("This artifact type has no registered public Agent result view. Read model estimates with "
                          "inspect_project_model_coefficients using run_ids " + json.dumps([source_run_id]) + "."
                          if artifact_type == "model_result"
                          else "This artifact type has no registered public Agent result view.")
                ),
            },
            "omitted_sections": omitted_sections,
        }

    def executed_workflow_results(self, record: Any, *, max_chars: int = 6000) -> list[dict[str, Any]]:
        """Public results of a just-executed workflow, step by step.

        The same public-result view inspect_operation_artifact serves, handed
        to the model with the execution receipt so a read-only workflow is
        answered in the turn that ran it.
        """

        state = ((record.outputs or {}).get("workflow_state") or {}).get("steps") or {}
        steps = {item.get("step_id"): item for item in (record.changes or {}).get("steps") or () if isinstance(item, dict)}
        results: list[dict[str, Any]] = []
        for step_id, step_state in state.items():
            model_branches, branches_omitted = _operation_model_branch_view(step_state)
            entry: dict[str, Any] = {
                "step_id": step_id,
                "operation_id": (steps.get(step_id) or {}).get("operation_id"),
                "status": step_state.get("status"),
                "read_with": {
                    "owner_run_id": record.target.get("run_id"),
                    "op_node_id": record.target.get("node_ref"),
                    "active_head_run_id": record.preconditions.get("active_head_run_id"),
                    "operation_record_id": record.record_id,
                },
                **({"model_branches": model_branches} if model_branches else {}),
                **({"model_branches_omitted": branches_omitted} if branches_omitted else {}),
                "artifacts": [],
            }
            if step_state.get("status") == "completed" and (step_state.get("produced_dataset") or {}).get("node_ref"):
                from ..validation_followups import dataset_source

                entry["input_for_next_step"] = {
                    "spec.source": dataset_source(step_id),
                    "use": "If this is the requested sample, bind this source on the consuming step. depends_on alone only orders steps.",
                }
            without_view: list[str] = []
            for artifact_id in step_state.get("artifact_ids") or ():
                source_run_id, registered_id, artifact = _resolve_operation_artifact(self.project_root, record, str(artifact_id))
                if artifact is None:
                    without_view.append(str(artifact_id))
                    continue
                artifact_type, sha256, payload = artifact
                public_result, _omitted = _public_operation_artifact_result(artifact_type, payload)
                if public_result is None and not (artifact_type == "model_result" and not model_branches):
                    without_view.append(str(artifact_id))
                    continue
                item: dict[str, Any] = {
                    "artifact_id": artifact_id, "artifact_type": artifact_type,
                    "evidence_ref": {"operation_record_id": record.record_id, "artifact_id": artifact_id,
                                     "artifact_type": artifact_type, "sha256": sha256,
                                     **({"source_run_id": source_run_id, "registered_artifact_id": registered_id}
                                        if (source_run_id, registered_id) != (record.target.get("run_id"), artifact_id) else {})},
                }
                if public_result is None:
                    item["available"] = False
                    item["reason"] = "Read model estimates with inspect_project_model_coefficients using the returned model_branches run_id."
                elif len(json.dumps(public_result, ensure_ascii=False, default=str)) > max_chars:
                    item["available"] = False
                    item["reason"] = "too large to include; read it with inspect_operation_artifact"
                else:
                    item["result"] = public_result
                entry["artifacts"].append(item)
            if without_view:
                # Files and records with no public result view (data copies, profiles, exports):
                # not numerical evidence, so only their ids, not a sha-bearing entry each.
                entry["artifacts_without_result_view"] = without_view
            if model_branches:
                entry["model_estimates"] = self._branch_estimates(model_branches)
            results.append(entry)
        research = getattr(record, "preconditions", {}).get("research")
        if research and results:
            from ...research_actions import next_actions
            from ...research_intents import summary

            receipt = summary(self.project_root, research, record, for_agent=True)
            results[-1]["research"] = receipt
            visible = receipt if receipt.get("results") else results[-1]
            visible["next_actions"] = next_actions(record.status)
        return results

    def produced_model_estimates(self, run_id: str) -> dict[str, Any]:
        """A confirmed refit's estimates in the inspect_project_model_coefficients view."""

        return self._branch_estimates([{"run_id": run_id}])

    def _branch_estimates(self, model_branches: list[dict[str, str]]) -> dict[str, Any]:
        """Every term of the first fitted branches, in the inspect_project_model_coefficients view.

        After a confirmed fit the Agent read these with a separate call in most model tasks
        (QRData round 7: 8 of 22); handing them over with the result saves that round trip.
        """

        models: list[dict[str, Any]] = []
        estimated, _named_in_runs_not_shown = head(model_branches, ESTIMATED_BRANCHES)
        for branch in estimated:
            run_id = branch["run_id"]
            try:
                run_root, fitted, not_shown = self._fitted_branch_coefficients(run_id, ESTIMATED_TERMS)
            except (ToolVisibleError, OSError, ValueError, TypeError, KeyError):
                continue  # the branch stays readable with inspect_project_model_coefficients
            for model in fitted:
                if not_shown:
                    model = {**model, "terms_not_shown": not_shown}
                attention = fit_attention(run_root, model)
                if attention is not None:
                    model = {**model, ATTENTION_FIELD: attention}
                models.append(model)
        shown = {model.get("run_id") for model in models}
        return {
            "models": models,
            "runs_not_shown": [branch["run_id"] for branch in model_branches if branch["run_id"] not in shown],
            "read_more_with": "inspect_project_model_coefficients (run_ids and terms not shown here)",
        }

    def inspect_notebook_workflow_results(
        self,
        request: InspectNotebookWorkflowResultsRequest,
    ) -> dict[str, Any]:
        """Discover committed Notebook workflows containing the selected run.

        Notebook confirmation has a separate append-only lifecycle from Agent
        operation records.  This bridge exposes only receipts that explicitly
        contain the currently selected run, then projects declared
        post-estimation artifacts through the same public-result boundary used
        elsewhere.  It never accepts a notebook id, option id, path, or source
        run id from the model.
        """

        canonical, node, _manifest = self._read_node_snapshot(
            request_id=request.request_id,
            owner_run_id=request.owner_run_id,
            op_node_id=request.op_node_id,
            active_head_run_id=request.active_head_run_id,
        )
        workflows = self._notebook_workflow_results_for_run(request.owner_run_id)
        omitted = max(len(workflows) - 4, 0)
        return {
            **canonical,
            "node": _bounded_node(node),
            "notebook_workflows": workflows[:4],
            "omitted_counts": {"notebook_workflows": omitted} if omitted else {},
            "omitted_sections": ["raw_artifact_payloads", "raw_rows"],
        }

    def _notebook_workflow_results_for_run(
        self,
        owner_run_id: str,
    ) -> list[dict[str, Any]]:
        """Read only committed receipts that prove membership of ``owner_run_id``."""

        notebooks_root = self.project_root / "notebooks"
        if not notebooks_root.is_dir():
            return []
        try:
            resolved_notebooks_root = notebooks_root.resolve()
        except OSError:
            return []

        workflows: list[dict[str, Any]] = []
        seen_receipts: set[tuple[str, str, str]] = set()
        for option_path in sorted(notebooks_root.glob("*/options/*.jsonl")):
            try:
                option_path.resolve().relative_to(resolved_notebooks_root)
                records = read_jsonl(option_path)
            except (OSError, ValueError):
                continue
            source_runs_by_revision = _notebook_source_runs_by_revision(records)
            for record in reversed(records):
                receipt = _committed_notebook_workflow_receipt(record)
                if receipt is None:
                    continue
                workflow_id = receipt["workflow_id"]
                option_revision = receipt["option_revision"]
                receipt_key = (str(option_path), workflow_id, str(option_revision))
                if receipt_key in seen_receipts:
                    continue
                branch_runs = receipt["branch_runs"]
                if owner_run_id not in {branch["run_id"] for branch in branch_runs}:
                    continue
                seen_receipts.add(receipt_key)
                source_run_id = source_runs_by_revision.get(option_revision)
                evidence, unavailable = self._notebook_post_estimation_evidence(
                    source_run_id=source_run_id,
                    artifact_ids=receipt["post_estimation_artifact_ids"],
                )
                workflows.append(
                    {
                        "workflow_id": workflow_id,
                        "plan_fingerprint": receipt["plan_fingerprint"],
                        "status": "completed",
                        "branch_runs": branch_runs[:8],
                        **({"branch_runs_omitted": len(branch_runs) - 8} if len(branch_runs) > 8 else {}),
                        "post_estimation_evidence": evidence[:16],
                        **({"post_estimation_evidence_omitted": len(evidence) - 16} if len(evidence) > 16 else {}),
                        "unavailable_post_estimation_artifact_count": unavailable,
                    }
                )
        return workflows

    def _notebook_post_estimation_evidence(
        self,
        *,
        source_run_id: str | None,
        artifact_ids: list[str],
    ) -> tuple[list[dict[str, Any]], int]:
        """Resolve receipt-declared source artifacts through a public view only."""

        if source_run_id is None:
            return [], len(artifact_ids)
        try:
            source_root = self._project_run_root(source_run_id)
        except ToolVisibleError:
            return [], len(artifact_ids)
        evidence: list[dict[str, Any]] = []
        unavailable = 0
        for artifact_id in artifact_ids[:16]:
            artifact = resolve_registered_artifact(source_root, artifact_id)
            if artifact is None:
                unavailable += 1
                continue
            artifact_type, sha256, payload = artifact
            public_result, _omitted = _public_operation_artifact_result(
                artifact_type, payload
            )
            if public_result is None:
                unavailable += 1
                continue
            evidence.append(
                {
                    "artifact_id": artifact_id,
                    "artifact_type": artifact_type,
                    "evidence_ref": {
                        "run_id": source_run_id,
                        "artifact_id": artifact_id,
                        "artifact_type": artifact_type,
                        "sha256": sha256,
                    },
                    "result": public_result,
                }
            )
        return evidence, unavailable + max(len(artifact_ids) - 16, 0)

    def _owned_record_for(self, request: InspectOperationArtifactRequest, *, chain_id: str,
                          session_id: str) -> OperationRecord:
        """The completed parent record this Chain and session own that the request names.

        By operation_record_id when given. Any other id is refused exactly as an id that names nothing, so a
        refusal never tells whether another conversation has such a record. Without one, by artifact_id, when
        exactly one owned record declares it (exactly, or as the suffix after its run prefix).
        """

        store = OperationRecordStore(self.project_root / "workbench", create=False)
        owned = sorted(
            (record for record in store.list_records()
             if record.status == "completed" and record.chain_id == chain_id
             and record.agent_session_id == session_id and record.workflow_step_id is None),
            key=lambda record: (record.updated_at, record.record_id), reverse=True)
        if request.operation_record_id:
            named = next((record for record in owned if request.operation_record_id in _record_ids(record)), None)
            if named is not None:
                return named
            hint = self._scope_hint(
                request.operation_record_id, chain_id=chain_id, session_id=session_id,
                owner_run_id=request.owner_run_id, op_node_id=request.op_node_id,
            )
            if hint:
                raise ToolVisibleError(hint[0] + ": " + hint[1])
            raise ToolVisibleError(
                "OPERATION_RESULT_NOT_IN_SCOPE: the completed operation is not "
                "available in this Chain and node scope."
                + reader_for_requested_id(request.operation_record_id, request.artifact_id)
                + " To read an artifact of this conversation by its id alone, omit operation_record_id."
            )
        declaring = [record for record in owned
                     if any(item == request.artifact_id or str(item).endswith(":" + request.artifact_id)
                            for item in _operation_artifact_ids(record))]
        if len(declaring) == 1:
            return declaring[0]
        if len(declaring) > 1:
            raise ToolVisibleError(
                f"ARTIFACT_ID_AMBIGUOUS: {len(declaring)} operations of this conversation declare artifact "
                f"{request.artifact_id}; give operation_record_id, one of "
                + json.dumps([record.record_id for record in declaring[:8]])
                + (f" and {len(declaring) - 8} more (inspect_completed_operations lists them all)."
                   if len(declaring) > 8 else "."))
        raise ToolVisibleError(
            f"OPERATION_RESULT_NOT_IN_SCOPE: no completed operation of this conversation declares artifact "
            f"{request.artifact_id}. Use an artifact_id a result of this conversation lists; "
            "inspect_completed_operations lists them."
        )

    def _scope_hint(self, record_id: str, *, chain_id: str, session_id: str,
                    owner_run_id: str, op_node_id: str) -> tuple[str, str] | None:
        """The status of an owned record that is not completed; status needs the exact node scope.

        A persisted running state is not evidence that a process is still alive,
        nor does a completed child run authorize reading without its parent receipt.
        """

        store = OperationRecordStore(self.project_root / "workbench", create=False)
        for record in store.list_records():
            if (record.chain_id == chain_id and record.agent_session_id == session_id
                    and record.workflow_step_id is None
                    and record_id in _record_ids(record)):
                if record.status in {"failed", "cancelled", "rejected", "stale", "aborted"}:
                    cause = str((record.error or {}).get("message") or "no cause was recorded")[:600]
                    return ("OPERATION_RESULT_NOT_COMPLETED",
                            f"operation {record.record_id} ended {record.status}: {cause}. It produced no artifacts, "
                            "so there is nothing of it to read. Address that cause in a new proposal, or read an "
                            "operation that inspect_completed_operations lists as completed.")
                if (record.status in {"pending", "submitted", "running", "recovering"}
                        and record.target.get("run_id") == owner_run_id
                        and record.target.get("node_ref") == op_node_id):
                    return ("OPERATION_RESULT_NOT_COMPLETED",
                            f"last persisted status: {record.status}; no completed operation receipt is available. "
                            "This status does not prove a process is running. Do not automatically rerun the operation. "
                            "Inspect its saved execution state and request human takeover to reconcile the completion "
                            "receipt; do not invent one. Artifacts remain unavailable.")
        return None

    def _completed_operation_records(
        self,
        *,
        owner_run_id: str,
        op_node_id: str,
        chain_id: str,
        session_id: str,
    ) -> list[OperationRecord]:
        """Select only terminal, caller-owned parent operation records."""

        store = OperationRecordStore(self.project_root / "workbench", create=False)
        records = [
            record
            for record in store.list_records()
            if record.status == "completed"
            and record.chain_id == chain_id
            and record.agent_session_id == session_id
            and record.target.get("run_id") == owner_run_id
            and record.target.get("node_ref") == op_node_id
            and record.workflow_step_id is None
        ]
        return sorted(records, key=lambda record: (record.updated_at, record.record_id), reverse=True)


def _table_node(project_root: Path, run_id: str, artifact_id: str) -> str | None:
    """The dataset node whose stored table is this registered artifact (a data step's output), if one is."""
    from ...graph_store import GraphStore
    from ..context_compiler import read_context_artifact_index

    try:
        index = read_context_artifact_index(project_root / "runs" / run_id)
    except (OSError, ValueError):
        return None
    entries = index.get("artifacts") if isinstance(index, dict) else None
    path = next((item.get("path") for item in entries if isinstance(item, dict)
                 and item.get("artifact_id") == artifact_id), None) if isinstance(entries, list) else None
    if not isinstance(path, str):
        return None
    try:
        nodes = GraphStore(runs_root=project_root / "runs").read(run_id).nodes
    except Exception:
        return None
    return next((node_id for node_id, node in nodes.items() if getattr(node, "payload_ref", None) == path), None)


def _record_ids(record: OperationRecord) -> set[str]:
    """The ids that name one operation record: its own and its workflow's.

    Results show both (``record_id`` and ``workflow_id``); the workflow id is
    derived from the record, so accepting it names the same record.
    """

    workflow_id = record.workflow_id or (record.execution or {}).get("workflow_id") or f"workflow_{record.record_id}"
    return {record.record_id, str(workflow_id)}
