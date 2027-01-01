"""Workflow results: bounded read-only context projection."""

from __future__ import annotations

import dataclasses
import json
import re
from functools import cache
from pathlib import Path
from typing import Any
from ..context_compiler import registered_artifacts_by_id, resolve_registered_artifact
from ..fit_attention import FIELD as ATTENTION_FIELD, fit_attention
from ..operations import OperationRecord, OperationRecordStore
from ..operation_outcome import produced_run
from ...repository.operation_records import (
    ACTIVE, UNSUCCESSFUL, completed_steps, operation_artifact_ids, operation_evidence, workflow_step_states,
)
from .result_selection import MAX_VALUES, item_fields, omitted, select_items
from ...services.calculation_outcome import UNSUPPORTED, public_calculation, record_calculations
from ...jsonl_store import read_jsonl
from ..bounds import Cut, head
from ...refusals import refuse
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
    _operation_model_branch_view,
    _public_operation_artifact_result,
)

#: Fitted branches and terms per branch whose estimates go out with an executed workflow's
#: results; the rest are named and stay readable with inspect_project_model_coefficients.
ESTIMATED_BRANCHES = 4
ESTIMATED_TERMS = 16
FIELDS_NAMED = 8


def _resolve_operation_artifact(project_root, sources, artifact_id):
    source = sources.get(artifact_id)
    if not source:
        return "", artifact_id, None
    run_id, registered_id = source
    artifact = resolve_registered_artifact(project_root / "runs" / run_id, registered_id)
    return run_id, registered_id, artifact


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
    """Route by ID shape alone. An entry ID and its digest form one result reference."""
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

        canonical, node, _manifest = self._read_node_snapshot(request)
        records = self._completed_operation_records(
            owner_run_id=request.owner_run_id,
            op_node_id=request.op_node_id,
            chain_id=chain_id,
            session_id=session_id,
        )
        omitted = max(len(records) - 8, 0)
        operations = [_bounded_completed_operation(record) for record in records[:8]]
        lookup = cache(registered_artifacts_by_id)
        for record, operation in zip(records, operations):
            if refs := self._completion_refs(record, lookup):
                operation["completion_refs"] = refs
        _attach_table_reads(self.project_root, request.owner_run_id, records, operations, lookup)
        return {
            **canonical,
            "node": _bounded_node(node),
            "completed_operations": operations,
            "omitted_counts": (
                {"completed_operations": omitted} if omitted else {}
            ),
            "omitted_sections": ["raw_artifact_payloads"],
        }

    def _completion_refs(self, record: OperationRecord, lookup=None) -> list[dict[str, str]]:
        """Name the producing run and artifact for every registered JSON reference."""
        _, addresses = operation_evidence(record)
        sources = self._declared_json_sources(addresses, lookup or cache(registered_artifacts_by_id))
        return [{"run_id": run_id, "artifact_id": artifact_id} for _, run_id, artifact_id in sources.value]

    def _declared_json_sources(self, sources, lookup, limit=16) -> Cut:
        checked, unchecked = head(sources.items(), limit)
        kept = []
        for item, source in checked:
            if source is None:
                continue
            run_id, registered = source
            path = lookup(self.project_root / "runs" / run_id).get(registered, {}).get("path")
            if isinstance(path, str) and Path(path).suffix.lower() == ".json":
                kept.append((item, run_id, registered))
        return Cut(kept, unchecked)

    def inspect_operation_artifact(
        self,
        request: InspectOperationArtifactRequest,
        *,
        chain_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        """Read public evidence by durable ID from a completed parent owned by this session and chain.

        Resolve the recorded target and flag any conflicting coordinates."""

        record, producer_head = self._owned_record_for(request, chain_id=chain_id, session_id=session_id)
        address = self._artifact_address(record, session_id, request, producer_head)
        canonical, node, _ = self._read_node_snapshot(address)
        _, sources = operation_evidence(record)
        item = _declared_artifact(record, request, sources, address)
        source_run_id, registered_id, artifact = _resolve_operation_artifact(self.project_root, sources, item)
        if artifact is None:
            self._artifact_unavailable(record, sources, item, source_run_id, registered_id)
        artifact_type, artifact_sha256, payload = artifact
        public_result, omitted_sections, status, selection = _artifact_view(request, artifact_type, payload)
        return {
            **({"selection": selection} if selection else {}),
            **canonical,
            "node": _bounded_node(node),
            "artifact_evidence": {
                "available": public_result is not None,
                "status": status,
                "evidence_ref": {
                    "operation_record_id": record.record_id,
                    "artifact_id": item,
                    "artifact_type": artifact_type,
                    "sha256": artifact_sha256,
                    **({"source_run_id": source_run_id, "registered_artifact_id": registered_id}
                       if (source_run_id, registered_id) != (address.owner_run_id, item) else {}),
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

    def _artifact_address(self, record, session_id, request, producer_head):
        chain_id = record.chain_id
        owner_run_id = str(record.target.get("run_id") or "")
        op_node_id = str(record.target.get("node_ref") or "")
        recorded = {"run_id": owner_run_id, "node_id": op_node_id}
        given = {"run_id": request.owner_run_id, "node_id": request.op_node_id}
        differing = {key: value for key, value in given.items() if value and value != recorded[key]}
        if differing:
            from ..tools import tool_note
            tool_note(f"operation {record.record_id} ran on node {op_node_id} of run {owner_run_id}; read it there "
                      f"(given {json.dumps(differing, ensure_ascii=False)}).")
        if request.active_head_run_id or producer_head:
            read_head = self._tool_read_head(chain_id, session_id,
                {"owner_run_id": owner_run_id, "active_head_run_id": request.active_head_run_id or producer_head})
        else:
            try:
                read_head = self._tool_read_head(chain_id, session_id, {"owner_run_id": owner_run_id})
            except ToolVisibleError:
                read_head = owner_run_id
        return dataclasses.replace(request, owner_run_id=owner_run_id, op_node_id=op_node_id, active_head_run_id=read_head)

    def _artifact_unavailable(self, record, sources, artifact_id, source_run_id, registered_id):
        lookup = cache(registered_artifacts_by_id)
        entry = lookup(self.project_root / "runs" / source_run_id).get(registered_id) if source_run_id else None
        path = entry.get("path") if entry else None
        suffix = Path(path).suffix.lower() if isinstance(path, str) else None
        table = (_table_index(self.project_root, source_run_id, {registered_id}, lookup).get(registered_id)
                 if suffix == ".csv" else None)
        table_node = table[0] if table else None
        if table_node is not None:
            raise ToolVisibleError(
                f"OPERATION_ARTIFACT_IS_A_TABLE: this artifact is the table a data step produced, node {table_node} "
                f"of run {source_run_id}. Read its rows with show_dataset_rows(run_id={json.dumps(source_run_id)}, "
                f"node_id={json.dumps(table_node)}), up to {SHOW_ROWS_MAX_LIMIT} rows a call with offset for more.")
        if suffix not in {None, ".json"}:
            json_ids = self._declared_json_sources(sources, lookup)
            others, more_others = head((item for item, _, _ in json_ids.value if item != artifact_id), 8)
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

    def executed_workflow_results(self, record: Any, *, max_chars: int = 6000) -> list[dict[str, Any]]:
        """Include public artifact views with the execution receipt to avoid a separate read."""

        if record.status != "completed":
            return []
        state, sources = operation_evidence(record)
        calculations = {key: item for key, item in record_calculations(record).items() if item["state"] in UNSUPPORTED}
        if state is None:
            return [{"step_id": key, "status": step["status"], "artifacts": []}
                    for key, step in workflow_step_states(record.outputs).items()
                    if isinstance(step, dict) and step.get("status") in ("failed", "running", "cancelled")]
        steps = {item.get("step_id"): item for item in (record.changes or {}).get("steps") or () if isinstance(item, dict)}
        results: list[dict[str, Any]] = []
        for step_id, step_state in state.items():
            model_branches, branches_omitted = _operation_model_branch_view(step_state)
            entry: dict[str, Any] = {
                "step_id": step_id,
                "operation_id": (steps.get(step_id) or {}).get("operation_id"),
                "status": step_state.get("status"),
                **({"calculation": public_calculation(calculations[step_id])} if step_id in calculations else {}),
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

                produced = step_state["produced_dataset"]
                entry["input_for_next_step"] = {
                    "spec.source": dataset_source(step_id),
                    "use": "Within this workflow bind this source on the consuming step. depends_on alone only orders steps.",
                }
                if (produced.get("run_id") == record.target.get("run_id") and produced.get("artifact_id")
                        and produced["artifact_id"] in (step_state.get("artifact_ids") or ())
                        and produced.get("content_sha256") and produced.get("result_fingerprint") == step_state.get("result_fingerprint")):
                    entry["read_table_with"] = {"tool": "show_dataset_rows", "arguments": {
                        "run_id": produced["run_id"], "node_id": produced["node_ref"]}}
            without_view: list[str] = []
            for artifact_id in step_state.get("artifact_ids") or ():
                source_run_id, registered_id, artifact = _resolve_operation_artifact(self.project_root, sources, str(artifact_id))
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
                    from ...services.statistic_evidence import PUBLIC_STATISTICS, value_refs

                    if (entry["operation_id"], artifact_type) in PUBLIC_STATISTICS:
                        refs = value_refs(item["evidence_ref"], public_result)
                        if refs and len(json.dumps(item, ensure_ascii=False)) + len(json.dumps(refs)) + 24 <= max_chars:
                            item["value_refs"] = refs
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
        """Include fitted terms in the same coefficient view as the project reader."""

        models: list[dict[str, Any]] = []
        selected = {}
        unique = dict.fromkeys((branch["run_id"], branch.get("model_id")) for branch in model_branches
                               if "model_id" not in branch or isinstance(branch["model_id"], str) and branch["model_id"])
        branches, omitted = head(unique, ESTIMATED_BRANCHES)
        for run, name in branches:
            if name is None:
                selected.setdefault(run, None)
            else:
                selected[run] = (selected.get(run) or set()) | {name}
        for run_id, names in selected.items():
            try:
                run_root, fitted, not_shown = self._fitted_branch_coefficients(run_id, ESTIMATED_TERMS, names)
            except (ToolVisibleError, OSError, ValueError, TypeError, KeyError):
                continue  # the branch stays readable with inspect_project_model_coefficients
            for model in fitted:
                if not_shown:
                    model = {**model, "terms_not_shown": not_shown}
                attention = fit_attention(run_root, model)
                if attention is not None:
                    model = {**model, ATTENTION_FIELD: attention}
                models.append(model)
        shown = {(model["run_id"], model["model_id"]) for model in models}
        runs = {run_id for run_id, _ in shown}
        missing = dict.fromkeys(b["run_id"] for b in model_branches
                                if b["run_id"] not in runs or "model_id" in b and (
                                    not isinstance(b["model_id"], str) or (b["run_id"], b["model_id"]) not in shown))
        return {
            "models": models,
            "runs_not_shown": list(missing),
            **({"branches_omitted": omitted} if omitted else {}),
            "read_more_with": "inspect_project_model_coefficients (run_ids and terms not shown here)",
        }

    def inspect_notebook_workflow_results(
        self,
        request: InspectNotebookWorkflowResultsRequest,
    ) -> dict[str, Any]:
        """Project only committed notebook receipts containing the selected run.

        Resolve post-estimation inputs from the receipt through the public artifact boundary."""

        canonical, node, _manifest = self._read_node_snapshot(request)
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

    def _project_head(self, record, session_id, project_chain_id):
        from ..chains import ChainStore
        from ..session import JsonlSessionRepository

        root = self.project_root / "workbench"
        try:
            session = JsonlSessionRepository(root, create=False).get_metadata(session_id)
            if session.get("role") != "main" or session.get("chain_id") != project_chain_id:
                return None
            chains = ChainStore(root, create=False)
            return chains.active_head(chains.get(record.chain_id), session_id)
        except (KeyError, ValueError):
            return None

    def _owned_record_for(self, request: InspectOperationArtifactRequest, *, chain_id: str,
                          session_id: str) -> tuple[OperationRecord, str | None]:
        """Resolve one owned parent by record or unique emitted artifact without disclosing foreign records."""

        store = OperationRecordStore(self.project_root / "workbench", create=False)
        key = request.operation_record_id
        if key and RECORD_ID_SHAPE.fullmatch(key):
            try:
                named = store.get(key)
            except (KeyError, ValueError):
                raise _out_of_scope(request) from None
            if named.agent_session_id != session_id or named.workflow_step_id is not None:
                raise _out_of_scope(request)
        else:
            scoped = [r for r in store.list_records() if r.chain_id == chain_id and r.agent_session_id == session_id
                      and r.workflow_step_id is None]
            if not key:
                return _declaring_record(scoped, request), None
            matches = [r for r in scoped if key in _record_ids(r)]
            if len(matches) > 1:
                raise refuse(ToolVisibleError,
                    "OPERATION_ID_AMBIGUOUS: several operations use this workflow id. Choose the exact operation_record_id.",
                    field="operation_record_id", choices=[r.record_id for r in matches if r.status == "completed"])
            if not matches:
                raise _out_of_scope(request)
            named = matches[0]
        producer_head = None
        if named.chain_id != chain_id:
            producer_head = self._project_head(named, session_id, chain_id)
            if not producer_head:
                raise _out_of_scope(request)
        if named.status == "completed":
            return named, producer_head
        if hint := _status_hint(named, request, producer_head):
            raise ToolVisibleError(hint)
        raise _out_of_scope(request)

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
            if record.chain_id == chain_id
            and record.agent_session_id == session_id
            and record.target.get("run_id") == owner_run_id
            and record.target.get("node_ref") == op_node_id
            and record.workflow_step_id is None and completed_steps(record) is not None
        ]
        return sorted(records, key=lambda record: (record.updated_at, record.record_id), reverse=True)


def _declared_artifact(record, request, sources, address):
    artifact_id = request.artifact_id
    if artifact_id in sources:
        return artifact_id
    matches = [key for key in sources if key.endswith(":" + artifact_id)]
    if len(matches) > 1 and f"{request.owner_run_id}:{artifact_id}" in matches:
        matches = [f"{request.owner_run_id}:{artifact_id}"]
    if len(matches) == 1:
        from ..tools import tool_note

        tool_note(f"artifact {artifact_id} is {matches[0]} of this operation; read that.")
        return matches[0]
    recorded = {"run_id": address.owner_run_id, "node_id": address.op_node_id}
    produced = None if sources else produced_run(record.to_dict())
    if produced:
        raise refuse(
            ToolVisibleError,
            f"OPERATION_ARTIFACT_NOT_DECLARED: this operation declares no artifacts; its result is the new run "
            f"{produced}. Read it with next_call, or inspect_result_summary with run_id={json.dumps(produced)}.",
            next_call={"tool_id": "read_reports", "arguments": {"run_id": produced}})
    if not sources:
        raise refuse(
            ToolVisibleError,
            "OPERATION_ARTIFACT_NOT_DECLARED: this operation declares no artifacts and produced no run; "
            "next_call shows what it recorded.",
            next_call={"tool_id": "inspect_completed_operations", "arguments": recorded})
    raise refuse(
        ToolVisibleError,
        "OPERATION_ARTIFACT_NOT_DECLARED: the artifact was not emitted by this completed operation. "
        "Do not remove a run prefix or guess a replacement: choose artifact_id from choices"
        + (" (inspect_completed_operations lists them all)." if len(sources) > 16 else "."),
        field="artifact_id", choices=list(sources))


def _artifact_view(request, artifact_type, payload):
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
                raise refuse(
                    ToolVisibleError,
                    f"SELECT_FIELD_NOT_IN_RESULT: no list in this result has items with the field {field!r}. "
                    "Read the result without select, or choose select.field from choices, the fields that "
                    "name its items" + (f" ({more_fields} more are not listed)." if more_fields else "."),
                    field="select.field", choices=fields)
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
    return public_result, omitted_sections, status, selection


def _status_hint(record, request, producer_head=None):
    if producer_head:
        selected_run, selected_node = request.status_focus
        owner = request.owner_run_id or selected_run
        if producer_head != owner:
            return None
        node = request.op_node_id or (selected_node if selected_run == owner else "")
        request = dataclasses.replace(request, owner_run_id=owner, op_node_id=node)
    if record.status in UNSUCCESSFUL:
        cause = str((record.error or {}).get("message") or "no cause was recorded")[:600]
        return (f"OPERATION_RESULT_NOT_COMPLETED: operation {record.record_id} ended {record.status}: {cause}. "
                "It produced no artifacts, so there is nothing of it to read. Address that cause in a new proposal, "
                "or read an operation that inspect_completed_operations lists as completed.")
    if (record.status in ACTIVE and record.target.get("run_id") == request.owner_run_id
            and record.target.get("node_ref") == request.op_node_id):
        return (f"OPERATION_RESULT_NOT_COMPLETED: last persisted status: {record.status}; "
                "no completed operation receipt is available. This status does not prove a process is running. "
                "Do not automatically rerun the operation. Inspect its saved execution state and request human "
                "takeover to reconcile the completion receipt; do not invent one. Artifacts remain unavailable.")
    return None


def _attach_table_reads(project_root, run_id, records, operations, lookup):
    """Offer a fresh inspection only for a visible producer's registered output in this run."""
    from ..workflow_contracts import STEP_PRODUCES_DATASET

    candidates = []
    for record, operation in zip(records, operations):
        states = workflow_step_states(record.outputs)
        for step in operation["workflow"]["steps"]:
            output = states[step["step_id"]].get("produced_dataset")
            if step["status"] != "completed" or not isinstance(output, dict) or output.get("run_id") != run_id:
                continue
            artifact = output.get("artifact_id")
            if artifact not in step["artifact_ids"] or not any(
                s.get("step_id") == step["step_id"] and s.get("operation_id") in STEP_PRODUCES_DATASET
                for s in (record.changes or {}).get("steps") or () if isinstance(s, dict)
            ):
                continue
            node, digest = output.get("node_ref"), output.get("content_sha256")
            if isinstance(node, str) and 0 < len(node) <= 300 and isinstance(digest, str) and DIGEST_SHAPE.fullmatch(digest):
                candidates.append((step, artifact, node, digest))
    if not candidates:
        return
    tables = _table_index(project_root, run_id, {artifact for _, artifact, _, _ in candidates}, lookup)
    for step, artifact, node, digest in candidates:
        if tables.get(artifact) == (node, digest):
            step["inspect_data_schema"] = {"run_id": run_id, "node_id": node}


def _table_index(project_root: Path, run_id: str, wanted: set[str], lookup) -> dict[str, tuple[str, str | None]]:
    """Join artifact and lineage metadata once per inspection without reading the tables."""
    from ...graph_store import GraphStore

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if isinstance(key, str) and key:
                result[key] = value if key not in result else None
        return {key: value for key, value in result.items() if value is not None}

    entries = lookup(project_root / "runs" / run_id)
    items = {key: entries[key] for key in wanted if key in entries}
    paths = {item["path"] for item in items.values() if isinstance(item.get("path"), str)}
    if not paths:
        return {}
    try:
        nodes = GraphStore(runs_root=project_root / "runs").read(run_id).nodes
    except Exception:
        return {}
    by_path = unique((node.payload_ref, key) for key, node in nodes.items() if getattr(node, "payload_ref", None) in paths)
    return {key: (by_path[item["path"]], item.get("sha256")) for key, item in items.items()
            if isinstance(item.get("path"), str) and item["path"] in by_path}


SCOPE_ERROR = "OPERATION_RESULT_NOT_IN_SCOPE: the completed operation is not available in this Chain and node scope."


def _out_of_scope(request):
    return ToolVisibleError(
        SCOPE_ERROR + reader_for_requested_id(request.operation_record_id, request.artifact_id)
        + " To read an artifact of this conversation by its id alone, omit operation_record_id."
    )


def _declaring_record(scoped, request):
    owned = sorted((r for r in scoped if completed_steps(r) is not None),
                   key=lambda r: (r.updated_at, r.record_id), reverse=True)
    declaring, in_run, preferred, other = [], [], [], []
    run = request.owner_run_id
    exact = f"{run}:{request.artifact_id}"
    suffix = ":" + request.artifact_id
    for record in owned:
        ids = operation_artifact_ids(record)
        if any(item == request.artifact_id or item.endswith(suffix) for item in ids):
            declaring.append(record)
            if run and exact in ids:
                in_run.append(record)
        elif not declaring:
            selected = run and (record.target.get("run_id") == run or produced_run(record.to_dict()) == run)
            (preferred if selected else other).extend(ids)
    if len(in_run) == 1:
        return in_run[0]
    if len(declaring) == 1:
        return declaring[0]
    if len(declaring) > 1:
        raise refuse(
            ToolVisibleError,
            f"ARTIFACT_ID_AMBIGUOUS: {len(declaring)} operations of this conversation declare artifact "
            f"{request.artifact_id}; choose operation_record_id from choices"
            + (" (inspect_completed_operations lists them all)." if len(declaring) > 16 else "."),
            field="operation_record_id", choices=[record.record_id for record in declaring])
    preferred.extend(other)
    declared = list(dict.fromkeys(preferred))
    if not declared:
        raise ToolVisibleError(
            f"OPERATION_RESULT_NOT_IN_SCOPE: no completed operation of this conversation declares artifact "
            f"{request.artifact_id}. This conversation has no completed operation that declares artifacts yet.")
    raise refuse(
        ToolVisibleError,
        f"OPERATION_RESULT_NOT_IN_SCOPE: no completed operation of this conversation declares artifact "
        f"{request.artifact_id}. Do not compose an id: choose artifact_id from choices, the ids this "
        "conversation's results declare" + (" (inspect_completed_operations lists them all)."
                                             if len(declared) > 16 else "."),
        field="artifact_id", choices=declared)

def _record_ids(record: OperationRecord) -> set[str]:
    """The ids that name one operation record: its own and its workflow's.

    Results show both (``record_id`` and ``workflow_id``); the workflow id is
    derived from the record, so accepting it names the same record.
    """

    workflow_id = record.workflow_id or (record.execution or {}).get("workflow_id") or f"workflow_{record.record_id}"
    return {record.record_id, str(workflow_id)}
