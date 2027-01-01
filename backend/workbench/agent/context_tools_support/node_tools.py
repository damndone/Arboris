"""Node tools: bounded read-only context projection."""

from __future__ import annotations
import re
from pathlib import Path
from collections.abc import Mapping
from typing import Any
from .iv_diagnostics import selected_iv_diagnostics
from ...artifacts import read_json
from ..chains import ChainHeadConflict, ChainStore
from ..context_compiler import (
    read_model_results,
    has_context_artifact_index,
    read_completion_artifact,
    read_context_artifact_index,
    read_context_run_manifest,
)
from ...diagnostic_preview import build_diagnostic_summary_preview, read_diagnostic_summary, preview_status
from ...domain import UNPUBLISHED_RUN_STATUSES
from ...diagnostic_preview.artifact_manifest import build_artifact_manifest
from ...graph_store import GraphStore, node_to_json
from ...lineage.node_index import named_nodes, read_node_index, runs_recording
from ...lineage.node_write_validation import build_rerun_operation_snapshot
from ...lineage.op_contract import RerunCatalog, resolve_operation_contract
from ...estimation_engine import engine_provenance
from ..operations import OperationRegistry
from ...contracts.workflow.options import build_option_vocabulary
from ..bounds import head, listed
from ..tools import ToolVisibleError
from ...services.lmm_coefficients import project_published_coefficients
from .figures import (
    _bounded_run_figure_evidence,
)
from .requests import (
    InspectArtifactPreviewRequest,
    InspectDiagnosticsRequest,
    InspectNodeContextRequest,
    NodeInspection,
    InspectOperationContractRequest,
    InspectResultSummaryRequest,
    OperationContractUnavailableError,
    _PROJECT_RUN_ID_RE,
)
from .summaries import (
    _bounded_artifact_manifest,
    _bounded_diagnostics,
    _bounded_node,
    _bounded_result_summary,
    _bounded_statistics_evidence,
    _executed_covariance,
    _node_public_result_evidence,
    _read_manifest,
)


_RUN_NAMING_KEYS = frozenset({"run_id", "child_run_id", "target_run_id"})
_PUBLISHED_FIELDS = {"owner_run_id": "run_id", "op_node_id": "node_id"}


def _cleaning_evidence(root):
    artifact = read_completion_artifact(root, "cleaning_actions", json_limit=256 * 1024)
    if not artifact or artifact.artifact_type != "metadata" or not artifact.payload:
        return {}
    actions = artifact.payload.get("actions")
    if not isinstance(actions, list):
        return {}
    records = [action for action in actions if isinstance(action, dict)]
    evidence = {}
    for action in records:
        rows = action.get("rows")
        if (action.get("action") == "duplicate_rows_found" and action.get("kept") is True
                and type(rows) is int and rows > 0):
            evidence = {"exact_repeats_kept": rows,
                        "scope": "At cleaning, before later filters. Verify observational units before deduplication."}
    kept, omitted = head([{"column": action["column"], "reason": action["reason"], "rows": action.get("rows")}
                          for action in records if action.get("action") == "keep_text"], 12)
    if kept:
        evidence["columns_kept_as_text"] = kept
        evidence["text_note"] = ("codes: digits that a number would change; other_values: rows holding text that is not "
                                 "a number; chosen: the user made it text.")
    if omitted:
        evidence["columns_kept_as_text_omitted"] = omitted
    return {"cleaning": {**evidence, "source": artifact.artifact_id}} if evidence else {}


def _runs_named_by(record: Any) -> set[str]:
    """Run ids named under a run key in an operation record's target, execution or outputs.

    Those are where it ran, the runs its execution opened (a fork's child run) and the runs it produced
    (a multi-step run's model branches); the proposed changes are not read, so a run the Agent merely
    named does not enter the scope.
    """
    if isinstance(record, Mapping):
        named = {value for key, value in record.items()
                 if key in _RUN_NAMING_KEYS and isinstance(value, str) and _PROJECT_RUN_ID_RE.fullmatch(value)}
        for value in record.values():
            named |= _runs_named_by(value)
        return named
    if isinstance(record, list):
        return {run for item in record for run in _runs_named_by(item)}
    return set()


def only_node_of_kind(requested: str, valid_ids: list[str]) -> str:
    """Name the run's single node of the requested kind, such as a refit's renamed model node."""
    kind = requested.partition(":")[0]
    same_kind = [node_id for node_id in valid_ids if node_id.partition(":")[0] == kind]
    if not kind or len(same_kind) != 1 or same_kind[0] == requested:
        return ""
    return f" The only {kind} node in this run is {same_kind[0]}; use it as node_id (target.node_ref) for this run."



def recorded_as_node_hash(runs_root, given) -> str:
    """What a value given as a run id really is, when a run recorded it as a node hash."""
    owners = runs_recording(runs_root, given) if given else {}
    if not owners:
        return ""
    choices = listed((f"run_id {run} with node_id {listed(nodes, 4, separator=' or ')}" for run, nodes in owners.items()), 4,
                     separator="; ")
    return f" {given} is the content hash of a node, not a run. It is recorded in: {choices}."


class NodeToolsMixin:
    def __init__(self, project_root: Path | str) -> None:
        self.project_root = Path(project_root).resolve()

    def _tool_node_id(self, arguments: Mapping[str, Any]) -> str:
        """A run's node id, also when given as the forest key `<node hash>::<node id>` or as that node hash alone.

        The project context lists nodes by forest key; the tools take the run's node id.
        A key whose hash is not that node's hash in the owner run is passed on unchanged,
        so validation still refuses it and lists the run's node ids.
        """
        raw = str(arguments.get("node_id") or arguments.get("op_node_id") or "")
        named = self._named_nodes(self._tool_run_id(arguments), raw)
        return named[0] if len(named) == 1 else raw

    def _named_nodes(self, run_id: str, name: str) -> list[str]:
        if not _PROJECT_RUN_ID_RE.fullmatch(run_id):
            return []
        try:
            return named_nodes(read_node_index(self.project_root / "runs" / run_id), name)
        except (OSError, ValueError):
            return []

    def _read_target(self, chain_id: str, session_id: str, arguments: Mapping[str, Any]) -> tuple[str, str, str]:
        """The run, node and head a read uses.

        A lineage key names a node by its content hash. When the hash is given as the run and this conversation's
        head recorded exactly that hash for exactly that node, the head is the run meant.
        """
        owner, head = self._tool_run_id(arguments), self._tool_read_head(chain_id, session_id, arguments)
        node = str(arguments.get("node_id") or arguments.get("op_node_id") or "")
        if owner != head and node and not (self.project_root / "runs" / owner).is_dir() \
                and self._named_nodes(head, f"{owner}::{node}") == [node]:
            from ..tools import tool_note

            tool_note(f"run_id {owner} is the content hash of {node} in run {head}, not a run; run {head} was read.")
            arguments, owner = {**arguments, "run_id": head}, head
        return owner, self._tool_node_id(arguments), head

    @staticmethod
    def _tool_run_id(arguments: Mapping[str, Any]) -> str:
        """The run a read names: run_id, the published name, or owner_run_id from a caller of the handler itself."""
        return str(arguments.get("run_id") or arguments.get("owner_run_id") or "")

    @staticmethod
    def _tool_node_given(arguments: Mapping[str, Any]) -> bool:
        return bool(arguments.get("node_id") or arguments.get("op_node_id"))

    def _tool_active_head(self, chain_id: str, requested: str, owner_run_id: Any = None, *,
                          session_id: str | None = None) -> str:
        """Use the durable head when this tool belongs to a managed Chain.

        Legacy read-only sessions have no ChainStore record yet and retain the
        existing selected-run behavior. Only read tools call this: a head that is not the
        conversation's is replaced by the conversation's own when the run read is of this
        conversation's lineage (see _in_read_scope). Mutation preconditions are checked elsewhere
        and stay exact.
        """

        if Path(chain_id).name != chain_id:
            # A project-wide conversation ("project:<root>") has no Chain record to hold a head.
            return requested
        try:
            return ChainStore(
                self.project_root / "workbench", create=False
            ).resolve_active_head(
                chain_id,
                requested_active_head_run_id=requested,
            )
        except KeyError:
            return requested
        except ChainHeadConflict as exc:
            # Told to the Agent: surfaced only as its class name, it kept passing a
            # model's own branch run as the head (paid fix4 round, panel, Ask: 8
            # refused reads and three nudges). The head is this conversation's own.
            from ..tools import ToolVisibleError, tool_note
            head = ChainStore(self.project_root / "workbench", create=False).resolve_active_head(chain_id)
            owner = owner_run_id if isinstance(owner_run_id, str) else ""
            if owner and self._in_read_scope(owner, head, chain_id=chain_id, session_id=session_id):
                # A read of a run of this conversation, under a head that is not its own: what the
                # refusal below would ask for. Read tools change nothing, so do it.
                tool_note(f"active_head_run_id {requested} is not this conversation's head {head}; a read takes "
                          f"the head from the conversation, so run {owner} was read under {head}. Reads may omit "
                          "active_head_run_id.")
                return head
            raise ToolVisibleError(
                f"ACTIVE_HEAD_MISMATCH: active_head_run_id must be this conversation's current head {head}, "
                f"not {requested}, and run {owner or '(none given)'} is not one this conversation produced or "
                f"derived from its head. To read a run of this conversation, pass it as run_id and omit "
                "active_head_run_id."
            ) from exc

    def _tool_read_head(self, chain_id: str, session_id: str, arguments: Mapping[str, Any]) -> str:
        """The head a read tool uses: the one the call gives, else this managed chain session's current head.

        A read changes nothing, and the head of a managed chain is the conversation's own, so a read that
        omits it is checked exactly as if it had passed that head.
        """
        owner = self._tool_run_id(arguments)
        if "active_head_run_id" in arguments:
            return self._tool_active_head(chain_id, str(arguments["active_head_run_id"]), owner,
                                          session_id=session_id)
        from ..session import JsonlSessionRepository
        from ..tools import tool_note

        if Path(chain_id).name != chain_id:
            if isinstance(owner, str) and owner:
                return self._tool_active_head(chain_id, owner, owner, session_id=session_id)
            from ...refusals import refuse

            raise refuse(ToolVisibleError, "Supply run_id: a whole-project conversation reads a run named by its "
                         "run_id. List the runs with next_call and pass one as run_id.",
                         next_call={"tool_id": "list_project_datasets", "arguments": {}})
        root = self.project_root / "workbench"
        try:
            session = JsonlSessionRepository(root, create=False).get_metadata(session_id)
            chain = ChainStore(root, create=False).get(chain_id)
        except KeyError:
            session, chain = {}, {}
        head = chain.get("active_head_run_id")
        if (session.get("role") != "chain" or session.get("chain_id") != chain_id
                or chain.get("chain_id") != chain_id or chain.get("agent_session_id") != session_id
                or chain.get("status") != "active" or not isinstance(head, str) or not head):
            raise ToolVisibleError("Supply active_head_run_id: this conversation has no managed chain head to use.")
        tool_note(f"Used this conversation's head {head} as active_head_run_id.")
        return self._tool_active_head(chain_id, head, owner, session_id=session_id)

    def _in_read_scope(self, run_id: str, head: str, *, chain_id: str, session_id: str | None) -> bool:
        """Whether ``run_id`` is of this conversation's lineage, decided by the records, not by the head.

        In scope: the head, a run an operation of this chain (and session, when known) names as its
        target, branch or produced run, and any run derived from one of those (dataset_source chain).
        A multi-step run's model branches and a fork's child run open new runs while the head stays,
        and reading them is reading this conversation's own results.
        """
        roots = {head}
        if self._derives_from(run_id, roots):
            return True
        from ..operations import OperationRecordStore

        try:
            records = OperationRecordStore(self.project_root / "workbench", create=False).list_records()
        except (OSError, ValueError, KeyError):
            records = []
        for record in records:
            if record.chain_id == chain_id and (session_id is None or record.agent_session_id == session_id):
                roots |= _runs_named_by([record.target, record.execution, record.outputs])
        return self._derives_from(run_id, roots)

    def _derives_from(self, run_id: str, head: str | set[str], *, limit: int = 20) -> bool:
        """Whether ``run_id`` is ``head`` (or one of a set of runs) or was derived from it (dataset_source chain)."""
        heads = {head} if isinstance(head, str) else set(head)
        current = run_id
        for _ in range(limit):
            if current in heads:
                return True
            try:
                manifest = read_context_run_manifest(self.project_root / "runs" / current)
            except (OSError, ValueError):
                return False
            current = ((manifest.get("dataset_source") or {}).get("source_run_id")) if isinstance(manifest, dict) else None
            if not isinstance(current, str) or not current:
                return False
        return False

    def inspect_node_context(
        self,
        request: InspectNodeContextRequest,
    ) -> dict[str, Any]:
        canonical, node, manifest = self._read_node_snapshot(request)
        return {
            **canonical,
            "node": _bounded_node(node),
            **({"covariance_executed": _executed_covariance(
                self.project_root / "runs" / request.owner_run_id,
                request.op_node_id.removeprefix("model:"),
            )} if node.get("stage") == "model" and request.op_node_id.startswith("model:") else {}),
            "run": {
                "run_id": request.owner_run_id,
                "status": manifest.get("status"),
                "started_at": manifest.get("started_at")
                or manifest.get("created_at"),
            },
        }

    def inspect_operation_contract(
        self,
        request: InspectOperationContractRequest,
        *,
        operation_registry: OperationRegistry,
        include_data_schema: bool = False,
    ) -> dict[str, Any]:
        """Return the registry identity plus the lineage-owned node contract."""

        from ..workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

        operation = operation_registry.require(request.operation_id, request.operation_version)
        if request.operation_id in WORKFLOW_STEP_SPEC_CONTRACTS and not operation.natural_language_enabled:
            raise OperationContractUnavailableError(
                f"{request.operation_id}@{request.operation_version} is a workflow step, "
                "not a top-level proposal contract. Inspect operation.multi_step@v1 "
                "and declare this step in changes.steps."
            )
        canonical, node, manifest = self._read_node_snapshot(request)
        contract_payload = self._editable_contract(request, operation, node.get("stage"), manifest)
        result = {
            **canonical,
            "target_type": node.get("stage"),
            "operation": {
                "operation_id": operation.operation_id,
                "operation_version": operation.operation_version,
                "effect_level": operation.effect_level,
                "scope_requirements": list(operation.scope_requirements),
            },
            "contract": contract_payload,
            "node": _bounded_node(node),
        }
        if include_data_schema:
            from .registration import inspected_address
            from .tool_specs import DATA_SCHEMA_BUDGET
            from ..tools import _json_size

            view = self._schema_at_snapshot(request, canonical, node, tabular=True)
            if _json_size({**view, "inspected_address": inspected_address(view)}) <= DATA_SCHEMA_BUDGET:
                result["data_schema"] = view["data_schema"]
                if view.get("omitted_sections"):
                    result["schema_omitted_sections"] = view["omitted_sections"]
            else:
                result["data_schema"] = {"available": False, "reason": "Schema exceeds the read budget. "
                                           "Use inspect_data_schema for a bounded view."}
        return result

    def _editable_contract(self, request, operation, stage, manifest):
        if operation.contract_owner == "operation_registry" and operation.editable_schema:
            view = _registry_contract(operation)
            if (builder := operation.vocabulary_builder) is not None:
                from ..workflow_contracts import workflow_step_vocabulary

                requested = request.step_operation_ids
                vocabulary = (workflow_step_vocabulary(detailed_steps=requested)
                              if builder is workflow_step_vocabulary else builder())
                view["step_vocabulary"] = _step_vocabulary_view(vocabulary, requested)
            return view

        catalog = RerunCatalog()
        contract = resolve_operation_contract(stage=stage, manifest=manifest, catalog=catalog)
        if contract is not None:
            view = {"op_type": contract.op_type, "schema_id": contract.schema_id,
                    "editable_schema": contract.editable_schema}
            if request.operation_id == "model.rerun":
                view.update(_rerun_contract_view(contract.editable_schema, operation, catalog))
                view["option_vocabulary_family"] = contract.op_type
            vocabulary = build_option_vocabulary(contract.op_type)
            if vocabulary is not None:
                view["option_vocabulary"] = vocabulary
            return view
        if operation.targets_run and operation.editable_schema:
            from ...services.rerun_service import run_record_node

            record_node = run_record_node(self.project_root, request.owner_run_id)
            if record_node is None:
                from ..operation_handlers.proposal_arguments import run_without_model_message

                raise OperationContractUnavailableError(run_without_model_message(request.operation_id, request.owner_run_id))
            return {"recorded_from": record_node, **_registry_contract(operation), "applies_to": "the whole run"}
        if "data_node" in operation.scope_requirements and operation.editable_schema:
            return _registry_contract(operation)
        from ...services.rerun_service import editable_rerun_nodes

        try:
            editable = editable_rerun_nodes(self.project_root, request.owner_run_id)
        except Exception:
            editable = []
        where = (f" It edits a model node; in run {request.owner_run_id} pass node_id "
                 + " or ".join(editable) + ".") if editable else ""
        raise OperationContractUnavailableError(
            f"no contract for {request.operation_id}@{request.operation_version} on {request.op_node_id} ({stage}).{where}"
        )

    def inspect_diagnostics(
        self,
        request: InspectDiagnosticsRequest,
    ) -> dict[str, Any]:
        """Return a bounded, read-only view of the existing diagnostic preview."""

        canonical, node, manifest = self._read_node_snapshot(request)
        run_root = self.project_root / "runs" / request.owner_run_id
        if manifest.get("status") in UNPUBLISHED_RUN_STATUSES:
            diagnostics, omitted = _bounded_diagnostics(build_diagnostic_summary_preview(run_root, manifest, []))
            return {**canonical, "node": _bounded_node(node), "diagnostics": diagnostics, "omitted_sections": omitted}
        persisted = []
        registered = has_context_artifact_index(run_root)
        if registered:
            # The old reader scans every model_results JSON, including potentially
            # large diagnostic row arrays. Use the existing size/SHA-bound reader
            # for this selected model; failed verification is never a legacy read.
            try:
                index = read_context_artifact_index(run_root)
            except (OSError, ValueError) as exc:
                raise ToolVisibleError("DIAGNOSTIC_INDEX_UNAVAILABLE: registered diagnostic index could not be read; no legacy fallback.") from exc
            if not isinstance(index, dict) or not isinstance(index.get("artifacts"), list):
                raise ToolVisibleError("DIAGNOSTIC_INDEX_UNAVAILABLE: registered diagnostic index is malformed; no legacy fallback.")
            entries = index["artifacts"]
            model_id = request.op_node_id.removeprefix("model:")
            # Versioned native packets retain their existing public owner reader;
            # do not introduce the full completion verifier/source-frame reader.
            if any(isinstance(item, dict) and item.get("artifact_type") == "model_result_packet"
                   and item.get("artifact_id") == f"{model_id}.result" for item in entries):
                from ...services.lmm_result_adapter import read_lmm_public_results
                models = read_lmm_public_results(run_root)
                model_sha = None
            else:
                model = read_completion_artifact(run_root, model_id) if request.op_node_id.startswith("model:") else None
                if (model is None or model.artifact_type != "model_result" or not model.payload
                        or model.payload.get("model_id") != model_id):
                    raise ToolVisibleError("DIAGNOSTIC_MODEL_UNAVAILABLE: selected registered model could not be verified within the bounded read limit; no legacy fallback.")
                models, model_sha = [model.payload], model.sha256
            if model_sha:
                for artifact_id, kind in ((f"diagnostics_{model_id}", "model_diagnostic"),
                                          (f"{model_id}.completion", "analysis_completion_evidence")):
                    artifact = read_completion_artifact(run_root, artifact_id)
                    value = {"model_id": model_id, "source": {"run_id": request.owner_run_id, "artifact_id": artifact_id},
                             "status": "unavailable", "reason": "Registered diagnostic exceeds the bounded read limit or could not be verified for this model; use explicit artifact inspection."}
                    payload = artifact.payload if artifact is not None else None
                    if (kind == "analysis_completion_evidence" and isinstance(payload, dict)
                            and models[0].get("model_type") == "iv_2sls" and "contract" in payload):
                        iv = selected_iv_diagnostics(run_root, model_id, model=model, companion=artifact)
                        if iv["status"] == "available":
                            value.update(status="available", source=iv["source"], summary={"iv": iv})
                            value.pop("reason")
                    elif (artifact is not None and artifact.artifact_type == kind and isinstance(payload, dict)
                            and payload.get("model_id") == model_id
                            and (kind != "analysis_completion_evidence" or payload.get("model_payload_sha256") == model_sha)):
                        value.update(status="available", source={**value["source"], "sha256": artifact.sha256},
                                     summary=payload.get("diagnostics", {}) if kind == "analysis_completion_evidence" else payload)
                        value.pop("reason")
                    persisted.append(value)
        else:
            models = read_model_results(run_root)
        preview = build_diagnostic_summary_preview(
            run_root,
            manifest,
            models,
        )
        diagnostics, omitted_sections = _bounded_diagnostics(preview, persisted=persisted)
        if not registered:
            diagnostics["evidence_verification"] = "Legacy preview; no registered artifact index was available for byte verification."
        elif model_sha is None:
            diagnostics["evidence_verification"] = "Native public preview; the added registered-risk projection is not covered. This does not establish an absence of diagnostic risk."
        return {
            **canonical,
            "node": _bounded_node(node),
            "diagnostics": diagnostics,
            "omitted_sections": omitted_sections,
        }

    def inspect_design_advisories(
        self,
        request: InspectResultSummaryRequest,
    ) -> dict[str, Any]:
        """Return what the run assumed but could not verify (v1.8.7 A2/A2b).

        Both artifacts are produced deterministically by the engine and are
        returned verbatim rather than summarised: an Agent re-deriving an
        effective sample size from a rounded design effect would produce a figure
        that reads as authoritative and disagrees with the result panel.
        """
        canonical, node, _manifest = self._read_node_snapshot(request)
        run_root = self.project_root / "runs" / request.owner_run_id

        def _read(relative: str, key: str) -> tuple[list[dict[str, Any]], int]:
            path = run_root / relative
            if not path.exists():
                return [], 0
            try:
                payload = read_json(path)
            except (OSError, ValueError):
                return [], 0
            entries = payload.get(key) or []
            # Bounded like every other agent-facing projection: a questionnaire
            # can raise a finding per column, and the whole list would crowd out
            # the rest of the context.
            shown, omitted = head(entries, 12)
            return [dict(entry) for entry in shown], omitted

        from ...measurement import split_proposable

        # Split rather than one list: an Agent must be able to tell the columns
        # whose value labels evidence a declaration from the ones that merely
        # share a shape with them. Batching the second kind into a proposal is a
        # guess the user cannot see afterwards.
        advisories, advisories_omitted = _read("measurement/advisory.json", "entries")
        proposable, uncertain = split_proposable(advisories)
        findings, findings_omitted = _read("measurement/design_precheck.json", "findings")
        return {
            **canonical,
            "node": _bounded_node(node),
            "measurement_advisories": proposable,
            "measurement_uncertain": uncertain,
            **_cleaning_evidence(run_root),
            **({"measurement_entries_omitted": advisories_omitted} if advisories_omitted else {}),
            "design_findings": findings,
            **({"design_findings_omitted": findings_omitted} if findings_omitted else {}),
            "note": (
                "Computed by the engine. Quote these figures rather than deriving "
                "your own, and raise them as questions, not conclusions."
            ),
        }

    def inspect_statistical_evidence(
        self,
        request: InspectResultSummaryRequest,
    ) -> dict[str, Any]:
        """Return only the run's statistical evidence packet.

        The same facts are reachable through inspect_result_summary, but tool
        choice is name-driven in practice: a question about post-hoc tests or
        effect sizes has to meet a tool whose name says so, or the model
        concludes the tests were never run.
        """

        canonical, node, _manifest = self._read_node_snapshot(request)
        run_root = self.project_root / "runs" / request.owner_run_id
        return {
            **canonical,
            "node": _bounded_node(node),
            "statistical_evidence": _bounded_statistics_evidence(run_root),
        }

    def inspect_result_summary(
        self,
        request: InspectResultSummaryRequest,
    ) -> dict[str, Any]:
        """Return bounded result facts without exposing raw model result payloads."""

        canonical, node, manifest = self._read_node_snapshot(request)
        run_root = self.project_root / "runs" / request.owner_run_id
        if (status := manifest.get("status")) in UNPUBLISHED_RUN_STATUSES:
            return {**canonical, "node": _bounded_node(node), "omitted_sections": ["raw_model_results"],
                    "result_summary": {"available": False, "summary_status": preview_status(status),
                                       "run_lifecycle_status": status, "persisted_models": [], "coefficient_rows": []}}
        model_results = read_model_results(run_root)
        source = read_diagnostic_summary(run_root)
        preview = build_diagnostic_summary_preview(run_root, manifest, model_results, source)
        summary, summary_status = source
        # Include the exact published LMM estimand, beyond the rounded rows.
        comparison_models = project_published_coefficients(run_root, model_results)
        node_id = node.get("id", "")
        model_id = node_id.removeprefix("model:") if node_id.startswith("model:") else None
        selected = next(
            (result for result in comparison_models if result.get("model_id") == model_id), None,
        ) if model_id is not None else None
        scoped_models = comparison_models
        if model_id is not None:
            scoped_models = [selected] if selected is not None else []
            coefficients = (summary or {}).get("coefficients_summary")
            table_ref = coefficients.get("full_table_ref") if isinstance(coefficients, dict) else None
            # A run narrative may describe a different model. Only old,
            # single-model runs can bind an unlabelled narrative by exclusion.
            selected_summary = selected is not None and (
                table_ref in (f"model_results/{model_id}.json", f"artifacts/model_results/{model_id}.result.json")
                or (table_ref is None and len(comparison_models) == 1)
            )
            if summary is not None and not selected_summary:
                summary = None
                summary_status = "unavailable_for_selected_model"
        result_summary = _bounded_result_summary(
            summary,
            summary_status=summary_status,
            preview=preview,
            model_results=scoped_models,
            comparison_models=comparison_models,
            run_root=run_root,
        )
        if model_id is not None:
            scope = {
                "model_id": model_id,
                "status": "available" if selected is not None else "unavailable",
                "narrative_scope": "selected_model" if selected_summary and summary else "unavailable",
            }
            provenance = engine_provenance(selected) if selected is not None else None
            if provenance is not None:
                result_summary = {"engine_provenance": {"model_id": model_id, **provenance}, **result_summary}
            if selected is not None and selected.get("model_type") == "iv_2sls":
                result_summary = {"iv_diagnostics": selected_iv_diagnostics(run_root, model_id), **result_summary}
            result_summary = {"model_scope": scope, **result_summary}
        omitted_sections = ["raw_model_results"]
        if result_summary["coefficient_rows_omitted"]:
            omitted_sections.append("coefficient_rows")
        return {
            **canonical,
            "node": _bounded_node(node),
            "result_summary": result_summary,
            "omitted_sections": omitted_sections,
        }

    def inspect_artifact_preview(
        self,
        request: InspectArtifactPreviewRequest,
    ) -> dict[str, Any]:
        """Return bounded artifact availability for the canonical node target."""

        canonical, node, manifest = self._read_node_snapshot(request)
        run_root = self.project_root / "runs" / request.owner_run_id
        lifecycle = str(manifest.get("status") or "completed")
        status = preview_status(lifecycle)
        pending = lifecycle in UNPUBLISHED_RUN_STATUSES
        artifact_manifest = _bounded_artifact_manifest(
            build_artifact_manifest(run_root, None if pending else read_model_results(run_root))
        )
        counts = {
            "sections": len(artifact_manifest),
            "expected": sum(
                value.get("expected") is True for value in artifact_manifest.values()
            ),
            "available": sum(
                value.get("available") is True for value in artifact_manifest.values()
            ),
        }
        return {
            **canonical,
            "node": _bounded_node(node),
            "artifact_preview": {
                "available": status == "complete",
                "preview_status": status,
                "run_lifecycle_status": lifecycle,
                "artifact_counts": counts,
                "artifact_manifest": artifact_manifest,
                "public_result_evidence": [] if pending else _node_public_result_evidence(
                    self.project_root,
                    owner_run_id=request.owner_run_id,
                    op_node_id=request.op_node_id,
                ),
                "figure_evidence": [] if pending else _bounded_run_figure_evidence(
                    self.project_root,
                    run_id=request.owner_run_id,
                    node=node,
                ),
            },
            "omitted_sections": ["raw_artifact_payloads", "raw_rows", "image_pixels"],
        }

    def _read_node_snapshot(self, request: NodeInspection) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        owner_run_id, op_node_id = request.owner_run_id, request.op_node_id
        runs_root = self.project_root / "runs"
        try:
            canonical, node = build_rerun_operation_snapshot(
                runs_root,
                request_id=request.request_id,
                owner_run_id=owner_run_id,
                op_node_id=op_node_id,
                active_head_run_id=request.active_head_run_id,
            )
        except ValueError as exc:
            message = str(exc)
            prefix, _, field = message.partition(":")
            if field.strip() in _PUBLISHED_FIELDS:
                message = f"{prefix}: {_PUBLISHED_FIELDS[field.strip()]}"
            if prefix not in {
                "invalid_operation_target",
                "context_stale",
                "context_mismatch",
            }:
                raise
            try:
                valid_ids = sorted(GraphStore(runs_root=runs_root).read(owner_run_id).nodes)
            except Exception:
                valid_ids = []
            targets = listed(valid_ids, 24) or "none"
            raise ToolVisibleError(
                f"{prefix.upper()}: {message}. Valid node IDs for run "
                f"{owner_run_id}: {targets}. Use one of them exactly as node_id."
                f"{only_node_of_kind(op_node_id, valid_ids)}{'' if valid_ids else recorded_as_node_hash(runs_root, owner_run_id)}"
            ) from exc
        manifest = _read_manifest(runs_root / owner_run_id)
        return canonical.model_dump(), node_to_json(node), manifest

    def _project_run_root(self, run_id: str) -> Path:
        """Resolve a project run identifier without accepting a filesystem path."""

        if not _PROJECT_RUN_ID_RE.fullmatch(run_id):
            raise ToolVisibleError(
                "PROJECT_RUN_ID_INVALID: run_ids must be project run identifiers, not paths."
            )
        runs_root = (self.project_root / "runs").resolve()
        run_root = (runs_root / run_id).resolve()
        if run_root.parent != runs_root or not run_root.is_dir():
            raise ToolVisibleError(
                f"PROJECT_RUN_NOT_FOUND: no completed project run is available for {run_id!r}."
            )
        return run_root



def _registry_contract(operation):
    return {"op_type": operation.operation_id, "schema_id": f"{operation.operation_id}@{operation.operation_version}",
            "editable_schema": operation.editable_schema, "contract_owner": "operation_registry"}


def _rerun_contract_view(editable_schema, operation, catalog):
    """Project manual controls onto the actual Agent patch, without changing either executor."""
    branches = operation.proposal_schema["properties"]["changes"]["oneOf"]
    writable = set(branches[0]["properties"])
    legacy = set(branches[1]["properties"])
    return {
        "editable_schema": [field for field in editable_schema if field["key"] in writable],
        "analysis_loop_editable_schema": [field for field in editable_schema if field["key"] in legacy],
        "analysis_loop_guidance": (
            "The legacy covariance/entity_col patch is only for the server-bound Analysis Loop and is "
            "never combined with model_type or any other model.rerun field. For normal OLS reruns use the model_options vocabulary."
        ),
        "family_switch_requirements": catalog.switch_requirements(writable),
        "family_switch_guidance": (
            "Source form fields are retained except model_options, which is owned by the target family; "
            "switching a source with nonempty options requires an explicit target-owned replacement. "
            "Required fields must be present in the retained source or be writable in this patch. "
            "To set new bindings outside this patch, inspect_operation_contract with "
            "operation_id=operation.multi_step and step_operation_ids=[model.genesis], "
            "then put the new specification in changes.steps[].spec. "
            "Do not put family binding fields into model_options. option_vocabulary describes the source "
            "family (option_vocabulary_family); a target family whose takes_model_options is false accepts "
            "none, so omit model_options when switching to it."
        ),
    }


#: Implementation identities in a step specification that tell a model nothing
#: about how to write the step.
_INTERNAL_STEP_KEYS = frozenset({
    "semantic_validator_key", "reference_resolver_key", "column_extractor_key", "dispatcher_key",
    "reconciler_key", "diff_builder_key", "verification_builder_key", "output_schema_ref", "scope",
    "effect_level", "scope_requirements", "confirmation_policy", "risk_class", "risk_level",
    "replayable_by_recipe", "capability_kind", "natural_language_enabled",
})


def _step_vocabulary_view(vocabulary: dict[str, Any], requested: tuple[str, ...]) -> dict[str, Any]:
    """The step vocabulary, sized to what the Agent asked for.

    Without ``requested``: every step as one line (summary and required
    fields), so all of them stay discoverable. With it: those steps' full
    specifications, minus implementation identities. Unknown ids are named
    so the Agent can correct them instead of guessing.
    """

    steps = vocabulary.get("step_operations") or {}
    shared = {key: value for key, value in vocabulary.items() if key != "step_operations"}
    if not requested:
        return {
            **shared,
            # "id: first sentence of the summary [required fields]" keeps the
            # whole catalogue discoverable in about a tenth of the full size.
            "step_index": [
                f"{operation_id}: {_first_sentence(spec.get('summary'))} [{', '.join(spec.get('required') or ())}]"
                for operation_id, spec in steps.items()
            ],
            "how_to_get_specs": (
                "Call inspect_operation_contract again with step_operation_ids set to the steps you will "
                "use (up to 12) to get their field names, types and allowed values."
            ),
        }
    from ...research_orchestration import family_step_contract, family_steps
    from ..progressive import progressive_disclosure
    from ..workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    published = () if progressive_disclosure() else family_steps()
    families = {operation_id: family_step_contract(operation_id) for operation_id in requested
                if operation_id not in steps and operation_id in published}
    unknown = [operation_id for operation_id in requested if operation_id not in steps and operation_id not in families]

    if any(c.produces_model_branches for name in requested
           if name in steps and (c := WORKFLOW_STEP_SPEC_CONTRACTS.get(name))):
        from ...contracts.model.family import MODEL_FAMILY_CONTRACTS

        shared["covariance_by_family"] = {name: list(c.genesis_covariances)
                                          for name, c in MODEL_FAMILY_CONTRACTS.items() if c.allows_covariance}
    from ...contracts.workflow.signature import source_bound_spec

    def published_spec(operation_id):
        spec = {key: value for key, value in steps[operation_id].items() if key not in _INTERNAL_STEP_KEYS}
        return source_bound_spec(operation_id, spec)

    return {
        **shared,
        "step_operations": {
            operation_id: published_spec(operation_id)
            for operation_id in requested
            if operation_id in steps
        } | families,
        **({"unknown_step_operation_ids": unknown,
            "known_step_operation_ids": sorted([*steps, *published])} if unknown else {}),
    }


def _first_sentence(text: object, limit: int = 90) -> str:
    sentence = str(text or "").split(". ")[0].strip().rstrip(".")
    return sentence if len(sentence) <= limit else sentence[: limit - 1].rstrip() + "…"
