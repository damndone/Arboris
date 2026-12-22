"""Registration: bounded read-only context projection."""

from __future__ import annotations
import dataclasses
import inspect
import json
from typing import Any
from ...contracts.common import closed_object
from ...analysis_loop.recovery import RECOVERY_ACTIONS
from ..operations import OperationRegistry
from ...refusals import refuse
from ..tools import ToolContext, ToolDefinition, ToolPermissionError, ToolVisibleError
from ..skill_tools import skill_tool_definitions
from ..extension_tools import extension_tool
from ..statistical_claim_tools import statistical_claim_tool
from ..chart_tool import chart_tool
from ..report_tools import report_read_tool, report_save_tool
from .analysis_loop import (
    AnalysisLoopContextError,
    inspect_analysis_loop_context,
    parse_analysis_loop_packet_payloads,
)
from .tool_specs import chain_tool_specs, global_tool_specs
from .requests import (
    InspectArtifactPreviewRequest,
    InspectCompletedOperationsRequest,
    InspectDataSchemaRequest,
    InspectDiagnosticsRequest,
    InspectNodeContextRequest,
    InspectNotebookWorkflowResultsRequest,
    InspectOperationArtifactRequest,
    InspectOperationContractRequest,
    InspectProjectCoefficientTransformsRequest,
    InspectProjectDatasetSchemaRequest,
    InspectProjectLinearInteractionEffectsRequest,
    InspectProjectModelCoefficientsRequest,
    InspectProjectModelFigureEvidenceRequest,
    InspectProjectNotebookWorkflowResultsRequest,
    InspectProjectNumericSummaryRequest,
    InspectProjectStatisticalEvidenceRequest,
    InspectRepeatedMeasuresRecipeRequest,
    InspectResultSummaryRequest,
    InspectTimeSeriesSummaryRequest,
    ListProjectDatasetsRequest,
    SHOW_ROWS_MAX_LIMIT,
    _run_local_node_id,
)


ADDRESS_PINS = ("active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")
SHOW_ROWS_OUTPUT_BUDGET = 65536
SHOW_ROWS_ENVELOPE_ROOM = 6144


def rows_that_fit(rows: list[dict[str, Any]], room: int) -> int:
    """How many leading rows fit, serialized, in ``room`` characters; at least one when there is one.

    A table cut later by the generic output budget would still claim every row in its summary; the
    tool cuts first and says how many rows it left out and where the next read starts.
    """
    used = 0
    for index, row in enumerate(rows):
        used += len(json.dumps(row, ensure_ascii=False, sort_keys=True)) + 16
        if used > room and index:
            return index
    return len(rows)


def inspected_address(output: Any) -> dict[str, Any] | None:
    """The target and preconditions a run_operation on the node just read copies unchanged, or None."""
    if not isinstance(output, dict) or "inspected_address" in output:
        return None
    if not all(isinstance(output.get(key), str) and output[key] for key in ("owner_run_id", "op_node_id", *ADDRESS_PINS)):
        return None
    return {"target": {"run_id": output["owner_run_id"], "node_ref": output["op_node_id"]},
            "preconditions": {key: output[key] for key in ADDRESS_PINS}}


def with_inspected_address(definition: ToolDefinition) -> ToolDefinition:
    """A read whose output names one node's context also hands back that node's ready-to-copy address."""
    if definition.side_effect != "none" or inspect.iscoroutinefunction(definition.handler):
        return definition
    handler = definition.handler

    def addressed(arguments: dict[str, Any], context: ToolContext) -> Any:
        output = handler(arguments, context)
        address = inspected_address(output)
        if address is None:
            return output
        view = {**output, "inspected_address": address}
        if (context.metadata.get("discovery") and definition.tool_id in
                {"inspect_data_schema", "inspect_operation_contract"}):
            from ...research_actions import BINDING_FACTS_BUDGET, inspection_actions
            from ..tools import _json_size

            actions = inspection_actions(definition.tool_id, view, context.metadata)
            if actions and _json_size({**view, **actions}) + BINDING_FACTS_BUDGET <= definition.max_output_budget:
                view.update(actions)
            elif ("next_actions" in actions
                  and _json_size({**view, "next_actions": actions["next_actions"]}) <= definition.max_output_budget):
                view["next_actions"] = actions["next_actions"]
        return view

    return dataclasses.replace(definition, handler=addressed)


def _exact_receipt(arguments):
    from .workflow_results import RECORD_ID_SHAPE

    key = arguments.get("operation_record_id")
    return isinstance(key, str) and RECORD_ID_SHAPE.fullmatch(key) is not None


def at_project_focus(tool, focus, guard, project_root):
    """Default only missing read coordinates. Never substitute a run for an explicit address."""
    from ..context import RESULT_READS
    from ..orchestration_permissions import result_test_disclosure

    active = focus.get("run_id")
    fields = tool.input_schema.get("properties", {})

    def normalize(arguments):
        args = tool.normalize(arguments) if tool.normalize else arguments
        if tool.tool_id == "inspect_operation_artifact" and _exact_receipt(args):
            return args
        if tool.side_effect == "none" and active and "run_id" in fields:
            args = {"run_id": active, **args}
            if ("node_id" in fields and args["run_id"] == active and "node_id" not in args
                    and focus.get("kind") in {"node", "dataset"} and focus.get("id")):
                args["node_id"] = focus["id"]
        return args

    def attributed(output, arguments):
        if not isinstance(output, dict):
            return output
        ref = (output.get("artifact_evidence") or {}).get("evidence_ref") or {}
        owner = ref.get("source_run_id") or output.get("run_id") or output.get("owner_run_id") or arguments.get("run_id")
        if tool.tool_id == "calculate":
            return {"run_id": None, "numeric_source": "Arithmetic on supplied operands, not run evidence.", **output}
        if owner:
            runs = [owner]
            scope = {"run_id": owner}
        else:
            batch = arguments.get("run_ids") or [item["run_id"] for key in ("figures", "effects", "transforms")
                                                for item in arguments.get(key, ()) if "run_id" in item]
            if not batch:
                return output
            unread = output.get("unread_run_ids") or ()
            runs = [r for r in dict.fromkeys(batch) if r not in unread]
            scope = {"run_ids": runs}
        counts = result_test_disclosure(project_root, runs) if tool.tool_id in RESULT_READS else {}
        return {**output, **scope, **counts}

    def scoped(arguments, context):
        if tool.side_effect != "none" and arguments.get("run_id"):
            guard(arguments["run_id"])
        context.metadata["project_focus_run_id"] = active
        if tool.tool_id == "inspect_operation_artifact":
            node = focus.get("id") if focus.get("kind") in {"node", "dataset"} else ""
            context.metadata["receipt_status_focus"] = (active or "", node or "")
        output = tool.handler(arguments, context)
        if inspect.isawaitable(output):
            async def finish():
                return attributed(await output, arguments)
            return finish()
        return attributed(output, arguments)

    return dataclasses.replace(tool, handler=scoped, normalize=normalize)


_PROJECT_REQUESTS = {
    "inspect_project_model_coefficients": InspectProjectModelCoefficientsRequest,
    "inspect_project_dataset_schema": InspectProjectDatasetSchemaRequest,
    "inspect_project_numeric_summary": InspectProjectNumericSummaryRequest,
    "inspect_project_model_figure_evidence": InspectProjectModelFigureEvidenceRequest,
    "inspect_project_linear_interaction_effects": InspectProjectLinearInteractionEffectsRequest,
    "inspect_project_coefficient_transforms": InspectProjectCoefficientTransformsRequest,
    "inspect_project_statistical_evidence": InspectProjectStatisticalEvidenceRequest,
    "inspect_project_notebook_workflow_results": InspectProjectNotebookWorkflowResultsRequest,
}


def _project_fields(schema):
    """Bind the declared reader fields once. Never take a method or a field name from a call."""
    if schema["type"] == "string":
        return str
    if schema["type"] == "array":
        item = _project_fields(schema["items"])
        return lambda values: tuple(item(value) for value in values)
    if schema["type"] == "object" and set(schema["required"]) == schema["properties"].keys():
        fields = tuple((key, _project_fields(value)) for key, value in schema["properties"].items())
        return lambda record: {key: convert(record[key]) for key, convert in fields}
    raise TypeError("Declare how to bind the new project evidence field")


def _project_reader(provider, session_id, spec):
    name = spec["tool_id"]
    request = _PROJECT_REQUESTS[name]
    convert = _project_fields(spec["input_schema"])
    scope = "chain" if "chain" in spec["scope_requirements"] else "project"

    def read(arguments, context):
        if context.session_id != session_id:
            raise ValueError(f"tool session is outside the registered {scope} scope")
        return getattr(provider, name)(request(**convert(arguments)))

    return read


_NODE_READERS = {
    "inspect_data_schema": InspectDataSchemaRequest,
    "inspect_notebook_workflow_results": InspectNotebookWorkflowResultsRequest,
    "inspect_node_context": InspectNodeContextRequest,
    "inspect_diagnostics": InspectDiagnosticsRequest,
    "inspect_design_advisories": InspectResultSummaryRequest,
    "inspect_statistical_evidence": InspectResultSummaryRequest,
    "inspect_result_summary": InspectResultSummaryRequest,
    "inspect_time_series_summary": InspectTimeSeriesSummaryRequest,
    "inspect_repeated_measures_recipe": InspectRepeatedMeasuresRecipeRequest,
    "inspect_artifact_preview": InspectArtifactPreviewRequest,
}


@dataclasses.dataclass(frozen=True, slots=True)
class _ChainReaders:
    provider: RegistrationMixin
    chain_id: str
    session_id: str
    registry: OperationRegistry

    def bind(self, spec):
        from ..export_operations import EXPORT_TOOLS

        name = spec["tool_id"]
        if name in _PROJECT_REQUESTS:
            spec["handler"] = _project_reader(self.provider, self.session_id, spec)
            return
        if name in EXPORT_TOOLS:
            invoke = self.local_export(name)
        elif name in _NODE_READERS:
            options = {"tabular": True} if name == "inspect_data_schema" else {}

            def invoke(arguments, context):
                address = self.node_address(arguments, name, _NODE_READERS[name])
                return getattr(self.provider, name)(address, **options)
        else:
            invoke = getattr(self, name)

        def handle(arguments, context):
            if context.session_id != self.session_id:
                raise ValueError("tool session is outside the registered chain scope")
            return invoke(arguments, context)

        spec["handler"] = handle
        if name == "inspect_operation_contract":
            spec["normalize"] = lambda args: _workflow_step_contract_request(args, self.registry)

    def node_address(self, arguments, name, request, **fields):
        return request(
            request_id=str(arguments.get("request_id") or name.replace("_", "-")),
            owner_run_id=self.provider._tool_run_id(arguments),
            op_node_id=self.provider._tool_node_id(arguments),
            active_head_run_id=self.provider._tool_read_head(self.chain_id, self.session_id, arguments),
            **fields,
        )

    def inspect_operation_contract(self, arguments, context) -> dict[str, Any]:
        include = arguments.get("include_data_schema") is True
        if include and not {"inspect_data_schema", "inspect_operation_contract"} <= set(
                context.metadata.get("request_tool_names", ())):
            raise ToolVisibleError("Both inspect_data_schema and inspect_operation_contract must be available. "
                                   "Omit include_data_schema for a contract-only read.")
        selected = arguments.get("research_capability")
        step_ids = tuple(str(item) for item in arguments.get("step_operation_ids") or ())
        if selected:
            from ...contracts.common.errors import OperationValidationError
            from ...research_actions import can_compose
            from ...research_orchestration import research_selection

            if step_ids == (selected,) or (arguments["operation_id"] == selected and not step_ids):
                arguments, step_ids = {**arguments, "operation_id": "operation.multi_step"}, ()
            if arguments["operation_id"] != "operation.multi_step" or step_ids:
                raise ToolVisibleError("Select operation.multi_step and omit step_operation_ids for research_capability.")
            scope = context.metadata
            if not can_compose(scope, scope.get("request_tool_names", ())):
                raise ToolVisibleError("Project permission required to compose this operation.")
            try:
                step_ids, selection = research_selection(selected, scope.get("read_policies", ()))
            except OperationValidationError as exc:
                raise ToolVisibleError(str(exc)) from exc
            except PermissionError as exc:
                raise ToolPermissionError(str(exc)) from exc
        result = self.provider.inspect_operation_contract(
            self.node_address(arguments, "inspect_operation_contract", InspectOperationContractRequest,
                operation_id=str(arguments["operation_id"]),
                operation_version=str(arguments.get("operation_version") or "v1"),
                step_operation_ids=step_ids,
            ),
            operation_registry=self.registry,
            include_data_schema=include,
        )
        if selected:
            contract = result["contract"]
            result["contract"] = {k: contract[k] for k in ("op_type", "schema_id", "contract_owner")}
            result.update(selection)
        return result

    def receipt_chain(self, owner, context):
        from ..chains import ChainStore

        if context.metadata.get("project_focus_run_id"):
            from .workflow_results import SCOPE_ERROR
            try:
                chains = ChainStore(self.provider.project_root / "workbench", create=False)
                return chains.unique_active_chain(self.session_id, owner) or self.chain_id
            except (KeyError, ValueError):
                raise refuse(ToolVisibleError, SCOPE_ERROR,
                             decide="Check the saved chain identities before retrying.") from None
        return self.chain_id

    def inspect_completed_operations(self, arguments, context) -> dict[str, Any]:
        owner = self.provider._tool_run_id(arguments)
        head = self.provider._tool_read_head(self.chain_id, self.session_id, arguments)
        return self.provider.inspect_completed_operations(
            InspectCompletedOperationsRequest(
                request_id=str(
                    arguments.get("request_id") or "inspect-completed-operations"
                ),
                owner_run_id=owner,
                op_node_id=self.provider._tool_node_id(arguments),
                active_head_run_id=head,
            ),
            chain_id=self.receipt_chain(owner, context),
            session_id=self.session_id,
        )

    def inspect_operation_artifact(self, arguments, context) -> dict[str, Any]:
        owner = self.provider._tool_run_id(arguments)
        return self.provider.inspect_operation_artifact(
            InspectOperationArtifactRequest(
                request_id=str(
                    arguments.get("request_id") or "inspect-operation-artifact"
                ),
                owner_run_id=owner,
                op_node_id=self.provider._tool_node_id(arguments) if self.provider._tool_node_given(arguments) else "",
                active_head_run_id=str(arguments.get("active_head_run_id") or ""),
                operation_record_id=str(arguments.get("operation_record_id") or ""),
                status_focus=context.metadata.get("receipt_status_focus", ("", "")),
                artifact_id=str(arguments["artifact_id"]),
                select=arguments.get("select") if isinstance(arguments.get("select"), dict) else None,
            ),
            chain_id=self.chain_id if _exact_receipt(arguments) else self.receipt_chain(owner, context),
            session_id=self.session_id,
        )

    def inspect_analysis_loop_context(self, arguments, context) -> dict[str, Any]:
        try:
            plan_diff, validation_packet, compare_packet = (
                parse_analysis_loop_packet_payloads(
                    plan_diff=arguments.get("plan_diff"),
                    validation_packet=arguments.get("validation_packet"),
                    compare_packet=arguments.get("compare_packet"),
                )
            )
            result = inspect_analysis_loop_context(
                source_context=arguments.get("source_context", {}),
                scope=str(arguments.get("scope", "")),
                plan_diff=plan_diff,
                validation_packet=validation_packet,
                compare_packet=compare_packet,
            )
        except AnalysisLoopContextError as exc:
            return {
                "status": "rejected",
                "error": {"code": exc.code, "message": str(exc)},
            }
        return {
            "status": result["status"],
            "context": result,
            "registered_actions": [
                action.to_dict() for action in RECOVERY_ACTIONS.values()
            ],
        }

    def submit_analysis_loop_intent(self, arguments, context) -> dict[str, Any]:
        from ..analysis_loop_driver import forward_analysis_intent

        decision = forward_analysis_intent(arguments["intent"])
        return {
            "status": "accepted" if decision.accepted else "rejected",
            "decision": decision.to_dict(),
            "registered_actions": [
                action.to_dict() for action in RECOVERY_ACTIONS.values()
            ],
        }

    def list_project_datasets(self, arguments, context) -> dict[str, Any]:
        raw_detail = arguments.get("detail_for", [])
        if not isinstance(raw_detail, list) or len(raw_detail) > 8:
            raise ToolVisibleError(
                "PROJECT_DATASET_DETAIL_INVALID: detail_for must contain at most eight run/node pairs."
            )
        detail_for: list[dict[str, str]] = []
        for index, item in enumerate(raw_detail):
            if not isinstance(item, dict) or set(item) != {"run_id", "node_id"}:
                raise ToolVisibleError(
                    "PROJECT_DATASET_DETAIL_INVALID: "
                    f"detail_for[{index}] must contain exactly run_id and node_id."
                )
            run_id = item.get("run_id")
            node_id = item.get("node_id")
            if not isinstance(run_id, str) or not run_id.strip() or not isinstance(node_id, str) or not node_id.strip():
                raise ToolVisibleError(
                    "PROJECT_DATASET_DETAIL_INVALID: detail_for identities must be non-empty strings."
                )
            detail_for.append({"run_id": run_id, "node_id": node_id})
        return self.provider.list_project_datasets(
            ListProjectDatasetsRequest(detail_for=tuple(detail_for))
        )

    def local_export(self, name):
        from ..export_operations import EXPORT_TOOLS, export_request, write_export
        from ...analysis_ledger import record_agent_action
        from ...research_specifications import EXPORTS

        operation = EXPORT_TOOLS[name]
        def handle(arguments, context):
            run_id, node, options = export_request(operation, arguments)
            self.provider._project_run_root(run_id)
            options = {key: options[key] for key in EXPORTS[operation].options if key in options}
            try:
                outputs = write_export(self.provider.project_root, operation, run_id, node, options,
                                       approved_source_fingerprint=None)
            except ValueError as exc:
                from ...egress import EgressPolicyError
                from ...script_export.plan import ScriptExportRefusal

                if operation == "export.analysis_script" and not isinstance(exc, (ScriptExportRefusal, EgressPolicyError)):
                    raise
                code = "DATASET_EXPORT_UNAVAILABLE" if operation == "export.dataset" else "SCRIPT_EXPORT_UNAVAILABLE"

                raise refuse(ToolVisibleError, f"{code}: {exc}",
                             decide="Review the selected export source, requested format and project permissions.") from exc
            summary = ("Local " + outputs["language"] + " script export" if "language" in outputs else
                       json.dumps(options, ensure_ascii=False, sort_keys=True)[:300])
            record_agent_action(self.provider.project_root, source=f"agent.{name}", steps=[operation],
                session_id=context.session_id, run_id=run_id, node_id=node, summary=summary)
            return outputs
        return handle


def _chain_definitions(specs):
    """Keep publication statically auditable against the egress inventory."""
    if "export_analysis_script" in specs:
        yield ToolDefinition(**specs["export_analysis_script"])
    if "export_dataset" in specs:
        yield ToolDefinition(**specs["export_dataset"])
    yield ToolDefinition(**specs["list_project_datasets"])
    yield ToolDefinition(**specs["inspect_data_schema"])
    if "inspect_completed_operations" in specs:
        yield ToolDefinition(**specs["inspect_completed_operations"])
        yield ToolDefinition(**specs["inspect_notebook_workflow_results"])
        yield ToolDefinition(**specs["inspect_operation_artifact"])
        yield ToolDefinition(**specs["inspect_analysis_loop_context"])
        yield ToolDefinition(**specs["submit_analysis_loop_intent"])
    yield ToolDefinition(**specs["inspect_node_context"])
    yield ToolDefinition(**specs["inspect_operation_contract"])
    if "inspect_diagnostics" in specs:
        yield ToolDefinition(**specs["inspect_diagnostics"])
        yield ToolDefinition(**specs["inspect_design_advisories"])
        yield ToolDefinition(**specs["inspect_statistical_evidence"])
        yield ToolDefinition(**specs["inspect_result_summary"])
    if "inspect_project_model_coefficients" in specs:
        yield ToolDefinition(**specs["inspect_project_model_coefficients"])
    if "inspect_artifact_preview" in specs:
        yield ToolDefinition(**specs["inspect_time_series_summary"])
        yield ToolDefinition(**specs["inspect_repeated_measures_recipe"])
        yield ToolDefinition(**specs["inspect_artifact_preview"])


def _project_definitions(provider, session_id):
    specs = global_tool_specs()
    for spec in specs.values():
        spec["handler"] = _project_reader(provider, session_id, spec)
    yield ToolDefinition(**specs["inspect_project_model_coefficients"])
    yield ToolDefinition(**specs["inspect_project_dataset_schema"])
    yield ToolDefinition(**specs["inspect_project_numeric_summary"])
    yield ToolDefinition(**specs["inspect_project_model_figure_evidence"])
    yield ToolDefinition(**specs["inspect_project_linear_interaction_effects"])
    yield ToolDefinition(**specs["inspect_project_coefficient_transforms"])
    yield ToolDefinition(**specs["inspect_project_notebook_workflow_results"])
    yield ToolDefinition(**specs["inspect_project_statistical_evidence"])


class RegistrationMixin:
    def _shared_tools(self, session_id, *, chain):
        scope = ("project", "chain") if chain else ("project",)
        rows = self.show_dataset_rows_tool(session_id=session_id, scope_requirements=scope)
        common = [
            *skill_tool_definitions(self.project_root, session_id=session_id),
            extension_tool(self.project_root, session_id=session_id),
            statistical_claim_tool(self, session_id=session_id),
            chart_tool(self.project_root, session_id=session_id),
            report_read_tool(self.project_root, session_id=session_id),
        ]
        return [
            *([rows, *common, report_save_tool(self.project_root, session_id=session_id)] if chain else [*common, rows]),
            self.calculate_tool(session_id=session_id, scope_requirements=scope),
            *self.conversation_recall_tools(session_id=session_id, scope_requirements=scope),
        ]

    def tool_definitions(self, *, chain_id: str, session_id: str, operation_registry: OperationRegistry | None = None,
                         scope="chain") -> list[ToolDefinition]:
        """Chain owns all tools. A main session already owns project readers."""
        from ..export_operations import EXPORT_TOOLS
        from ..workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

        registry = operation_registry or OperationRegistry()
        disabled = set(EXPORT_TOOLS.values()).difference(registry.chain_tool_operation_ids())
        direct = [name for name in registry.operation_ids() if name not in WORKFLOW_STEP_SPEC_CONTRACTS and name not in disabled]
        specs = chain_tool_specs(top_level_operation_ids=direct, scope=scope, disabled_exports=disabled)
        readers = _ChainReaders(self, chain_id, session_id, registry)
        tools = []
        if scope == "chain":
            tools.extend(self._shared_tools(session_id, chain=True))
        elif scope == "focused":
            tools.append(report_save_tool(self.project_root, session_id=session_id))
        for spec in specs.values():
            readers.bind(spec)
        tools.extend(_chain_definitions(specs))
        return [with_inspected_address(tool) for tool in tools]

    def show_dataset_rows_tool(
        self, *, session_id: str, scope_requirements: tuple[str, ...]
    ) -> ToolDefinition:
        """Rows for the user's screen; the provider receives only the summary
        unless the project's sharing policy allows rows (workbench.egress)."""

        def show_dataset_rows(
            arguments: dict[str, Any],
            context: ToolContext,
        ) -> dict[str, Any]:
            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered scope")
            from ...data_operations import DataColumnCastValidationError
            from ...services.dataset_view import dataset_page

            run_id = str(arguments.get("run_id") or "")
            node_id = _run_local_node_id(str(arguments.get("node_id") or ""))
            self._project_run_root(run_id)
            offset = int(arguments.get("offset") or 0)
            limit = int(arguments.get("limit") or 20)
            try:
                page = dataset_page(self.project_root, run_id, node_id, offset=offset, limit=limit)
            except (DataColumnCastValidationError, ValueError, FileNotFoundError) as exc:
                raise ToolVisibleError(f"DATASET_ROWS_UNAVAILABLE: {exc}") from exc
            requested = [str(column) for column in arguments.get("columns") or []]
            unknown = [column for column in requested if column not in page["columns"]]
            if unknown:
                raise ToolVisibleError(
                    f"DATASET_ROWS_UNAVAILABLE: unknown columns {unknown}; the dataset has {page['columns']}"
                )
            columns = requested or page["columns"]
            numbered = list(zip(page["row_numbers"],
                                [{column: row.get(column) for column in columns} for row in page["rows"]]))
            shown = rows_that_fit([row for _, row in numbered], SHOW_ROWS_OUTPUT_BUDGET - SHOW_ROWS_ENVELOPE_ROOM)
            kept = numbered[:shown]
            rows_omitted = len(numbered) - shown
            first = offset + 1 if shown else offset
            return {
                "run_id": run_id,
                "node_id": node_id,
                "columns": columns,
                "total_rows": page["total_rows"],
                "offset": offset,
                "row_numbers": [number for number, _ in kept],
                "rows": [row for _, row in kept],
                **({"rows_omitted": rows_omitted,
                    "rows_omitted_reason": "the rows asked for do not fit in one result",
                    "read_omitted_rows_with": {"tool_id": "show_dataset_rows", "arguments": {
                        "run_id": run_id, "node_id": node_id, "offset": offset + shown}}}
                   if rows_omitted else {}),
                # The only part of this result a remote provider receives under
                # the default data-sharing policy (see workbench.egress).
                "egress_summary": (
                    f"Rows {first}-{offset + shown} of {page['total_rows']} "
                    f"({len(columns)} column{'s' if len(columns) != 1 else ''}) "
                    f"of {node_id} in run {run_id} are shown to the user in Workbench."
                ),
            }


        return ToolDefinition(
            tool_id="show_dataset_rows",
            version="v1",
            input_schema=closed_object({
                "run_id": {"type": "string", "minLength": 1, "maxLength": 200},
                "node_id": {"type": "string", "minLength": 1, "maxLength": 300},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": SHOW_ROWS_MAX_LIMIT},
                "columns": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "maxItems": 40,
                },
            }, required=["run_id", "node_id"]),
            side_effect="none",
            scope_requirements=scope_requirements,
            max_output_budget=SHOW_ROWS_OUTPUT_BUDGET,
            handler=show_dataset_rows,
            description=(
                "User row table (receipt if private). "
                "Show rows of one dataset node (e.g. stage:raw, stage:cleaned or a "
                "derived dataset) to the user as a table in Workbench, when the user "
                "asks to see records. Under the project's data-sharing policy the rows "
                "may stay on the user's computer: you then receive only a summary of "
                "what was shown. Do not repeat or guess row values; describe data with "
                "summaries, frequencies or models instead."
            ),
        )

    def conversation_recall_tools(
        self, *, session_id: str, scope_requirements: tuple[str, ...]
    ) -> list[ToolDefinition]:
        """Search and read this project's earlier conversations (agent/recall.py)."""

        from ..recall import read, search
        from ..request_details import request_details_tool
        from ..session import JsonlSessionRepository

        def repository() -> JsonlSessionRepository:
            return JsonlSessionRepository(self.project_root / "workbench", create=False)

        def search_conversations(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered scope")
            hits = search(repository(), str(arguments["query"]), limit=int(arguments.get("limit") or 8))
            return {"hits": hits, "note": "A record of what was said, not verified results."}

        def read_conversation(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered scope")
            try:
                return read(
                    repository(),
                    str(arguments["session_id"]),
                    around_entry_id=arguments.get("around_entry_id"),
                    before=int(arguments.get("before", 4)),
                    after=int(arguments.get("after", 4)),
                )
            except KeyError as exc:
                raise ToolVisibleError(f"PROJECT_CONVERSATION_NOT_FOUND: {exc.args[0]}") from exc

        return [
            request_details_tool(self.project_root, session_id, scope_requirements),
            ToolDefinition(
                tool_id="search_project_conversations",
                version="v1",
                description=(
                    "Search this project's conversations (including the earlier, summarized part of this one) "
                    "for what the person asked or decided and what you answered. Returns passages with their "
                    "session and entry ids. Tool results are not searchable; inspect evidence again by id."
                ),
                input_schema=closed_object({
                    "query": {"type": "string", "minLength": 1, "maxLength": 300},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 12},
                }, required=["query"]),
                side_effect="none",
                scope_requirements=scope_requirements,
                max_output_budget=8192,
                handler=search_conversations,
            ),
            ToolDefinition(
                tool_id="read_project_conversation",
                version="v1",
                description=(
                    "Read messages of one of this project's conversations, around an entry id from "
                    "search_project_conversations, or from its start."
                ),
                input_schema=closed_object({
                    "session_id": {"type": "string", "minLength": 1, "maxLength": 200},
                    "around_entry_id": {"type": "string", "minLength": 1, "maxLength": 128},
                    "before": {"type": "integer", "minimum": 0, "maximum": 12},
                    "after": {"type": "integer", "minimum": 0, "maximum": 12},
                }, required=["session_id"]),
                side_effect="none",
                scope_requirements=scope_requirements,
                max_output_budget=12288,
                handler=read_conversation,
            ),
        ]

    def calculate_tool(
        self, *, session_id: str, scope_requirements: tuple[str, ...]
    ) -> ToolDefinition:
        """Arithmetic on result values, done in code (agent.numeric_grounding)."""

        def calculate(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered scope")
            from ..numeric_grounding import calculate as run

            return run(arguments.get("calculations") or ())

        return ToolDefinition(
            tool_id="calculate",
            version="v1",
            input_schema=closed_object({
                "calculations": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": closed_object({
                        "label": {"type": "string", "maxLength": 120},
                        "expression": {"type": "string", "minLength": 1, "maxLength": 400},
                    }, required=["expression"]),
                },
            }),
            side_effect="none",
            scope_requirements=scope_requirements,
            max_output_budget=8192,
            handler=calculate,
            description=(
                "Do arithmetic on numbers from results: differences, ratios, sums, "
                "percentages, odds ratios (exp), logs, square roots. Write each "
                "expression with the full values copied from the results, e.g. "
                "'5.1234 - 4.0221' or 'exp(0.4312)'. For a confidence interval use the "
                "two-sided critical value t_critical(0.95, df) or z_critical(0.95), never a "
                "typed constant. Never compute or round a number "
                "yourself: every number in your answer is checked against the results "
                "and this tool's values before the user sees it."
            ),
        )

    def global_tool_definitions(self, *, session_id: str, notebook_service: Any = None) -> list[ToolDefinition]:
        """Expose bounded project evidence readers to the Main Agent.

        These tools inspect server-persisted aggregate evidence without transferring model
        payloads into its context. It can show data rows to the user; they
        reach the model only when the project's sharing policy allows rows.
        """

        from .notebook_state import notebook_state_tool

        return [
            notebook_state_tool(self.project_root, session_id=session_id, notebook_service=notebook_service),
            *self._shared_tools(session_id, chain=False),
            *_project_definitions(self, session_id),
        ]


def _workflow_step_contract_request(arguments: dict[str, Any], registry: OperationRegistry) -> dict[str, Any]:
    """A workflow step named as the operation means that step of operation.multi_step (8 refusals)."""

    from ...research_orchestration import family_steps
    from ..tools import tool_note

    named = arguments.get("operation_id")
    if not registry.requires_workflow(named) and named not in family_steps():
        return arguments
    tool_note(f"{named} is a workflow step; read as operation.multi_step with step_operation_ids [{named}].")
    requested = arguments.get("step_operation_ids", [])
    if isinstance(requested, str):
        tool_note("step_operation_ids takes a list; the single value was used as a one-item list.")
        requested = [requested]
    if isinstance(requested, list) and named not in requested:
        requested = [named, *requested]
    return {**arguments, "operation_id": "operation.multi_step", "step_operation_ids": requested}
