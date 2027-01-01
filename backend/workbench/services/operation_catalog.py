"""Read-only projection of the same declarations used by Agent execution.

Discovery never asserts that an arbitrary, unvalidated spec is executable.
The execution service must recheck source ownership, freshness and admission.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

from .. import AGENT_ENABLED
from ..native_build import NativeBuildError, default_output, verify_build
from ..native_research import NATIVE_RESEARCH_OPERATIONS
from .operation_presentation import describe_impact, named_alternatives, present
from .workflow_capability_registry import validation_only_reason


_DECLARED_ROUTES = (
    ("model.custom", "notebook_routes", "/notebooks/{notebook_id}/options/{option_id}/confirm-and-execute", None,
     ("notebook_option", "admitted_capability_binding", "trusted_execution_gateway"), "notebook"),
    ("graph.fork", "agent_fork_routes", "/agent/fork-proposals", "/agent/sessions/{session_id}/proposals/{proposal_id}/confirm", ("graph_node",), "agent"),
    ("operation.multi_step", "operation_routes", "/operations/run", "/operations/run", ("dataset_or_model_or_upload",), "analyze"),
    ("data.column.cast", "data_operation_routes", "/data-operations/column-cast/preview", "/data-operations/column-cast/confirm", ("dataset_node",), "graph"),
    ("data.columns.cast", "data_operation_routes", "/data-operations/columns-cast/preview", "/data-operations/columns-cast/confirm", ("dataset_node",), "graph"),
    ("code.execute", "data_operation_routes", "/data-operations/code-execute/preview", "/data-operations/code-execute/confirm", ("dataset_node", "risk_authorization"), "graph"),
    ("model.rerun", "rerun_routes", "/runs/{run_id}/rerun", None, ("run", "editable_node",), "graph"),
    ("metadata.edit", "rerun_routes", "/runs/{run_id}/rerun", None, ("run", "editable_node",), "data"),
    ("data.import", "projects_routes", "/uploads", None, ("project",), "new_analysis"),
    ("model.draft", "drafts_routes", "/pipeline-drafts/genesis", None, ("verified_upload",), "new_analysis"),
    ("model.compare", "graph_routes", "/compare-nodes", None, ("model_nodes",), "graph"),
    ("table.export", "runs_routes", "/runs/{run_id}/report/result-table-export", None, ("run",), "table"),
    ("data.export", "runs_routes", "/runs/{run_id}/datasets/export/preview", "/runs/{run_id}/datasets/export", ("dataset_node",), "data"),
    ("script.export", "script_export_routes", "/runs/{run_id}/script-export", None, ("run",), "graph"),
)

DEDICATED_ROUTES = tuple(route for route in _DECLARED_ROUTES if AGENT_ENABLED or route[-1] != "agent")


def _field_hints(schema: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    hints = {}
    required = schema.get("required", [])
    for name, field in schema.get("properties", {}).items():
        kind = field.get("type")
        if isinstance(kind, list):
            kind = next((value for value in kind if value != "null"), None)
        control = "select" if "enum" in field else {
            "number": "number", "integer": "number", "boolean": "checkbox",
            "array": "list", "object": "object",
        }.get(kind, "text")
        hints[name] = {"control": control, "required": name in required}
    return hints


def _target_availability(
    project_root: str | None,
    source_run_id: str | None,
    source_node_id: str | None,
    source_artifact_id: str | None,
) -> dict[str, str]:
    target = (project_root, source_run_id, source_node_id, source_artifact_id)
    if not all(target):
        return {"status": "needs_target", "reason_code": "TARGET_REQUIRED",
                "message": "Select a project, dataset run, dataset node and its artifact."}
    from ..statistical_exploration import resolve_statistical_source

    try:
        resolve_statistical_source(
            Path(str(project_root)), source_run_id=str(source_run_id),
            source_node_id=str(source_node_id), source_artifact_id=str(source_artifact_id),
        )
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "unavailable", "reason_code": "TARGET_INVALID", "message": str(exc)}
    return {"status": "needs_parameters", "reason_code": "SPEC_VALIDATION_REQUIRED",
            "message": "Source ownership is verified; supply parameters for operation-specific validation and confirmation."}


def _selected_target(project_root: str | None, target: Mapping[str, Any]):
    """Validate the same target as execution without materializing uploads."""
    if not project_root:
        return {"status": "needs_target", "reason_code": "PROJECT_REQUIRED",
                "message": "Select a project for this target."}, None, None
    from .manual_operations import _resolve_target
    from ..postestimation.comparison_data import SavedModelReview
    from ..research_specifications import model_id_from_ref

    try:
        root = Path(project_root).expanduser().resolve()
        review = columns = None
        if target["kind"] == "model_node":
            from ..data_operations.casts import verified_model_input
            from ..data_operations.frames import read_column_names
            from .research_history import registered_model_source

            source = registered_model_source(root, target["run_id"], target["node_id"])
            verified_model_input(source.path, source.sha256)
            columns = read_column_names(source.path)
            review = SavedModelReview(root / "runs" / source.run_id, model_id_from_ref(target["node_id"]))
        else:
            _resolve_target(root, target)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return {"status": "unavailable", "reason_code": "TARGET_INVALID", "message": str(exc)}, None, None
    return {"status": "needs_parameters", "reason_code": "SPEC_VALIDATION_REQUIRED",
            "message": "Target ownership is verified. Preview validates the request. Some data and engine checks occur during execution."}, review, columns


def _model_availability(operation_id: str, contract: Any, state: dict, review: Any) -> dict:
    if not contract.model_reference_fields or state["status"] == "unavailable":
        return dict(state)
    if review is None:
        return {"status": "needs_parameters", "reason_code": "MODEL_REFERENCE_REQUIRED",
                "message": "Select a completed model, or bind model_ref to a producing step in this workflow."}
    from ..contracts.common.errors import OperationValidationError, WorkflowExecutionError
    from ..postestimation.core import PostestimationRefusal

    try:
        review.require(operation_id, contract)
    except PostestimationRefusal as exc:
        return {"status": "unavailable", "reason_code": exc.code, "message": exc.message}
    except WorkflowExecutionError as exc:
        return {"status": "unavailable", "reason_code": "MODEL_EVIDENCE_REQUIRED", "message": str(exc)}
    except OperationValidationError as exc:
        return {"status": "unavailable", "reason_code": "MODEL_INCOMPATIBLE", "message": str(exc)}
    return dict(state)


def dedicated_route(route):
    identity, _, path, confirmation_path, targets, surface = route
    execution = {"kind": "dedicated", "method": "POST", "path": path, "surface": surface}
    if confirmation_path:
        execution["confirmation_path"] = confirmation_path
    return {"id": identity, "target_requirements": list(targets), "execution": execution,
            "confirmation_policy": "required" if confirmation_path else "endpoint_validation"}


def _route_index(pairs):
    routes = {}
    for identity, entry in pairs:
        if identity in routes:
            raise ValueError(f"Declare {identity} only once in DEDICATED_ROUTES.")
        routes[identity] = entry
    return routes


def dedicated_bindings(operation_id=None, describe=dedicated_route):
    routes = _route_index((row[0], row) for row in DEDICATED_ROUTES)
    return {key: describe(row) for key, row in routes.items() if operation_id is None or operation_id == key}


def _declarations(registry, routes, only):
    remaining = dict(routes)
    for operation, version, definition, contract in registry.catalog_entries(only=only):
        yield operation, version, definition, contract, remaining.pop(operation, None)
    for operation, binding in remaining.items():
        yield operation, "v1", None, None, binding


def _descriptions(registry, dedicated, *, only=None, schema=True):
    for operation, version, definition, contract, route in _declarations(registry, dedicated, only):
        if route:
            execution = deepcopy(route["execution"])
        elif contract is None or contract.gateway_required or validation_only_reason(operation, contract):
            execution = {"kind": "unavailable", "method": None, "path": None}
        else:
            execution = {"kind": "workflow", "method": "POST", "path": "/operations/run"}
        if contract is not None:
            summary = contract.summary
        elif definition is not None:
            summary = definition.ui_description
        else:
            summary = route.get("summary", "")
        targets = route["target_requirements"] if route else definition.scope_requirements
        entry = {"id": operation, "version": version, "category": operation.split(".")[0],
                 **present(operation, summary), "summary": summary, "target_requirements": list(targets),
                 "execution": execution}
        if schema and (not route or "request_schema" in execution):
            if contract is not None:
                entry["spec_schema"] = contract.to_schema()
            elif definition is not None:
                entry["spec_schema"] = deepcopy(registry.require(operation, version).editable_schema)
            else:
                entry["spec_schema"] = deepcopy(execution["request_schema"])
        yield entry, definition, contract


def operation_guide(operation_id=None, *, schema=False, describe_route=None):
    """Use catalog declarations without computing execution availability or unrelated request schemas."""
    from .operation_registry import OperationRegistry

    routes = dedicated_bindings(operation_id, describe_route or dedicated_route)
    return [entry for entry, _, _ in _descriptions(OperationRegistry(), routes, only=operation_id, schema=schema)]


def _model_form(properties, family):
    """Transmit only the changes to shared field definitions for this estimator."""
    from ..contracts.model.genesis_schema import project_model_fields

    fields = {key: dict(value) for key, value in properties.items()}
    schema = {"properties": fields}
    required = set()
    project_model_fields(schema, family, required)
    fields.pop("outcome")
    predictors = fields.pop("predictors")
    if family.column_variants:
        selector, variants = family.column_variants
        fields[selector]["enum"] = [name for name, _ in variants]
    if family.allows_covariance:
        fields["covariance"].update(title="Standard errors", **{
            "x-placeholder": f"Default ({family.new_analysis_covariance or family.default_covariance})",
            "description": "Applies to all models unless overridden in a model.",
        })
    engine = fields.get("estimation_engine")
    if engine:
        engine.update(title="Estimation engine", **{"x-placeholder": "Default engine", "description": ""})
    if family.opt_in_v2_covariances:
        engine.update({"x-enum-labels": {"v2": "Rust v2 (experimental)"},
                       "description": "Rust v2 requires numeric predictors and robust HC1 errors. No weights or groups."})
        fields["covariance"]["x-enum-labels"] = {"robust": "Robust (HC1)", "hc3": "Robust (HC3)"}
        schema["x-v2-covariances"] = family.opt_in_v2_covariances
    if "fast" in family.genesis_engines:
        engine.update({"x-enum-labels": {"fast": "Fast (experimental)"},
                       "description": "Uncovered inputs use the reference engine. Last digits may differ."})
    schema["required"] = sorted(required - {"outcome", "predictors"})
    schema["x-min-predictors"] = predictors["minItems"]
    schema["properties"] = {key: {k: v for k, v in field.items() if properties[key].get(k) != v}
                            for key, field in fields.items()}
    return schema


def _describe_model_form(properties):
    """Present the shared workflow inputs without changing execution or replay contracts."""
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
    from ..contracts.model.genesis_schema import workflow_executable_families
    from ..engine.capabilities import model_label

    families = workflow_executable_families()
    labels = {key: model_label(key) for key in families}
    column = {"type": "string", "minLength": 1, "x-column": True}
    columns = {"type": "array", "items": column, "uniqueItems": True}
    for key, title in (("iv_endog", "Endogenous variables"), ("iv_instruments", "Excluded instruments"),
                       ("entity_col", "Entity"), ("time_col", "Period"), ("did_mode", "Treatment definition")):
        properties[key]["title"] = title
    forms = {key: _model_form(properties, MODEL_FAMILY_CONTRACTS[key]) for key in families}
    properties["model_family"].update({
        "x-model-forms": forms,
        "enum": families, "x-enum-labels": labels, "title": "Model type",
        "description": "Choose an estimator. Preview checks its requirements before you run it.",
    })
    properties["branches"].update({
        "title": "Models", "minItems": 1, "default": [{"branch_id": "fit", "predictors": []}],
        "description": "Add another model to compare specifications using the same estimator.",
        "items": {"title": "Model", "type": "object", "additionalProperties": False, "required": ["branch_id", "outcome", "predictors"], "properties": {
            "branch_id": {"type": "string", "minLength": 1, "title": "Model name"},
            "outcome": {**column, "title": "Outcome (Y)"},
            "predictors": {**columns, "title": "Predictors (X)", "description":
                           "Numeric terms enter linearly. Add categorical terms separately for indicator coding."},
            "categorical": {**columns, "title": "Categorical terms"},
            "polynomials": properties["polynomials"], "covariance": properties["covariance"],
        }},
    })


def operation_catalog(
    *, project_root: str | None = None, source_run_id: str | None = None,
    source_node_id: str | None = None, source_artifact_id: str | None = None,
    dedicated_operations: Sequence[Mapping[str, Any]] = (),
    target: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Publish every registered identity, including composition-only steps."""
    from .capability_contract import capability_inventory
    from .operation_registry import OperationRegistry

    registry = OperationRegistry()
    capabilities: dict[str, list[str]] = {}
    for item in capability_inventory(registry=registry):
        for operation_id in set((*item.proposed_by, *item.composable_as)):
            capabilities.setdefault(operation_id, []).append(item.capability_id)
    target_state = _target_availability(project_root, source_run_id, source_node_id, source_artifact_id)
    review = columns = None
    if target is not None:
        target_state, review, columns = _selected_target(project_root, target)
    dedicated = _route_index((item["id"], item) for item in dedicated_operations)
    entries = {}
    native_availability: dict[str, dict[str, str]] = {}
    for entry, definition, contract in _descriptions(registry, dedicated):
        operation_id = entry["id"]
        if operation_id == "model.genesis":
            _describe_model_form(entry["spec_schema"]["properties"])
        entry["field_hints"] = _field_hints(entry["spec_schema"])
        if definition is None:
            binding = dedicated[operation_id]
            entries[operation_id] = {
                **entry,
                "confirmation_policy": binding["confirmation_policy"], "risk_level": "mutating",
                "output_schema_ref": None, "declaration_source": binding["declaration_source"],
                "capability_ids": [], "column_resolver": None,
                "availability": {"status": "needs_parameters", "reason_code": "DEDICATED_REQUEST_REQUIRED",
                                 "message": "Use the existing endpoint's request contract; source and parameter checks run there."},
            }
            continue
        availability = (_model_availability(operation_id, contract, target_state, review)
                        if contract is not None and target_state["status"] != "needs_target" else dict(target_state))
        native = NATIVE_RESEARCH_OPERATIONS.get(operation_id)
        if native is not None and availability["status"] == "needs_parameters":
            if native.module not in native_availability:
                module_path = Path(__file__).resolve().parents[3] / "native" / native.module
                try:
                    verify_build(module_path, default_output(module_path))
                except NativeBuildError:
                    native_availability[native.module] = {
                        "status": "unavailable", "reason_code": "NATIVE_BUILD_REQUIRED",
                        "message": f"Build and verify this module with native/{native.module}/build.py, then restart Workbench.",
                    }
                else:
                    native_availability[native.module] = availability
            availability = native_availability[native.module]
        if contract and (reason := validation_only_reason(operation_id, contract)):
            availability = {"status": "unavailable", "reason_code": "VALIDATION_ONLY", "message": reason}
        elif contract and (reason := contract.gateway_required):
            availability = {"status": "unavailable", "reason_code": "AUTHORIZED_GATEWAY_REQUIRED", "message": reason}
        elif operation_id in dedicated:
            availability = {"status": "needs_parameters", "reason_code": "DEDICATED_REQUEST_REQUIRED",
                            "message": "Use the dedicated endpoint's request contract and existing confirmation flow."}
        elif contract is None:
            availability = {"status": "unavailable", "reason_code": "MANUAL_LIFECYCLE_REQUIRED",
                            "message": "This standalone operation requires its proposal and confirmation lifecycle; it is not a workflow step."}
        policy = contract if contract and operation_id not in dedicated else definition
        entries[operation_id] = {
            **entry,
            "confirmation_policy": policy.confirmation_policy, "risk_level": policy.risk_level,
            "output_schema_ref": contract.output_schema_ref if contract is not None else None,
            "declaration_source": "WORKFLOW_STEP_SPEC_CONTRACTS" if contract is not None else "OperationRegistry",
            "capability_ids": sorted(set(capabilities.get(operation_id, []))),
            "column_resolver": contract.column_extractor_key if contract is not None else None,
            "availability": availability,
        }
        if operation_id == "prediction.native_forest_apply":
            from .native_prediction_apply import saved_forest_choices

            entries[operation_id]["saved_models"] = saved_forest_choices(project_root) if project_root else []
    operations = [entries[key] for key in sorted(entries)]
    return {"catalog_version": "workbench.operations/v1", "total": len(operations), "operations": operations,
            **({} if columns is None else {"model_columns": columns})}


def operation_permission(operation_id, changes, *, risk_level=None, within_budget=True, scope=None):
    from ..operation_approvals import request_for_operation

    contracts = None
    if operation_id == "operation.multi_step":
        from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

        contracts = WORKFLOW_STEP_SPEC_CONTRACTS
    return request_for_operation(operation_id, changes, contracts=contracts, risk_level=risk_level,
                                 within_budget=within_budget, scope=scope)


def request_for_proposal(repository, registry, proposal, *, within_budget=True, scope=None, guard=None, plan=...):
    from dataclasses import replace
    from .analysis_integrity import SelectionGuard

    definition = registry.require(proposal.operation_id, proposal.operation_version)
    request = operation_permission(proposal.operation_id, proposal.changes,
        risk_level=definition.risk_level, within_budget=within_budget, scope=scope)
    run_id, node_ref = proposal.target.get("run_id"), proposal.target.get("node_ref")
    if run_id and node_ref:
        from ..analysis_loop.lifecycle import latest_target_correction

        correction = latest_target_correction(repository, proposal.session_id, run_id, node_ref)
        if correction is not None and not correction["confirmed"]:
            request = replace(request, target_decision_required=True)
    operation_ids = [part.operation_id for part in request.components] or [request.operation_id]
    origin = (guard or SelectionGuard(repository)).check(proposal, operation_ids, plan=plan)
    return replace(request, selection_conflict=origin) if origin else request


def research_contract(operation):
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    return WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation)


def research_requirements(operation):
    from ..operation_approvals import permission_class

    contract = research_contract(operation)
    return contract.requirements(permission_class(operation, risk_level=contract.step.risk_level).value)


def _recipe_inputs(outputs, step_id, dependencies, declaration, spec):
    """Track only columns that the runtime can recreate in topological order."""
    inherited = set().union(*(outputs.get(key, ()) for key in dependencies))
    outputs[step_id] = (inherited | {r["output_name"] for r in spec["recipes"]}
                        if declaration.replayable_by_recipe else inherited)
    return inherited


def preflighted_steps(checks):
    """Reuse a completed input decision, including a valid refusal, or defer an upstream dependency."""
    return {item.get("workflow_step_id", item.get("step_id")) for item in checks
            if item["status"] == "passed" or item["code"] in {"UPSTREAM_SOURCE_PENDING", "METHOD_NOT_APPLICABLE", "GROUP_INPUTS_PENDING"}}


def check_direct_inputs(frame, steps, *, project_root=None, target=None, effects=None):
    """Reject invalid direct bindings and identify operations that need no second pack review."""
    from types import SimpleNamespace
    from ..research_contracts import reject_blocked_inputs

    items = [SimpleNamespace(**{"depends_on": (), **s}) if isinstance(s, dict) else s for s in steps]
    checks = []
    check_workflow_inputs(items, frame, checks, project_root=project_root, target=target, direct=True)
    reject_blocked_inputs(checks)
    if effects is not None:
        from .operation_presentation import reviewed_effects

        effects.extend(reviewed_effects(checks))
    return preflighted_steps(checks)


def check_workflow_inputs(steps, frame, checks, *, project_root=None, target=None, cache=None,
                          direct=False, require_sample=False) -> set[str]:
    """Check normalized steps once, returning only roles bound to the original source."""
    from importlib.util import find_spec

    from .family_evidence import head
    from ..postestimation.comparison_data import check_model_owner
    from ..postestimation.core import PostestimationRefusal
    from ..contracts.common.errors import WorkflowExecutionError
    from ..contracts.common.errors import OperationValidationError
    from ..design_precheck import check_model_bindings
    from ..research_contracts import (
        SOURCE_CHECK_CELLS, check_exploration_groups, automatic_exploration_group, check_native_input, check_frame_size,
        check_test_bindings, input_check as _check,
    )
    from ..statistical_tests import assess_test_inputs

    cache = {} if cache is None else cache
    groups_checked = set()
    reviews = {}
    original_columns = set()
    recipe_columns: dict[str, set[str]] = {}
    source_preserving_recipes: set[str] = set()
    for item in steps:
        op, spec = item.operation_id, item.spec
        contract = research_contract(op)
        declaration = contract.step
        fields = [] if direct else [f"{field}.{name}" if name else field
                  for field, value in spec.items() if field not in {"source", "source_artifact_fingerprint", "data_input_fingerprint"}
                  for name in (value if isinstance(value, dict) and value else [""])]
        bound, request = contract.bind(spec)
        replayed = _recipe_inputs(recipe_columns, item.step_id, item.depends_on, declaration, spec)
        uses_recipe = not bound.isdisjoint(replayed)
        source = spec.get("source")
        if source is None or source["from_step"] in source_preserving_recipes:
            original_columns.update(bound - replayed)
            if declaration.replayable_by_recipe:
                source_preserving_recipes.add(item.step_id)
        columns, columns_omitted = head([] if direct else sorted(bound), 32)
        parameter_fields, fields_omitted = head(sorted(fields), 32)
        details = {"operation_id": op, "workflow_step_id": item.step_id,
                   "columns": [str(column)[:160] for column in columns],
                   **({"columns_omitted": columns_omitted} if columns_omitted else {}),
                   "parameter_fields": [str(field)[:160] for field in parameter_fields],
                   **({"parameter_fields_omitted": fields_omitted} if fields_omitted else {})}
        adapter = contract.adapter
        if not direct and adapter and adapter.required_module and find_spec(adapter.required_module) is None:
            checks.append(_check("L1", "blocked", "OPTIONAL_DEPENDENCY_MISSING",
                                 f"{op} needs the {adapter.required_module} module. Use an environment with it available.",
                                 **details))
            continue
        kind = contract.input_check
        if kind == "model_binding" and declaration.model_reference_fields:
            try:
                ready = check_model_owner(project_root, (target or {}).get("run_id"), op,
                                          declaration, item.step_id, spec, reviews=reviews)
            except PostestimationRefusal as exc:
                checks.append(_check("L1", "blocked", exc.code, exc.message[:600], **details))
                continue
            except (ValueError, OperationValidationError, WorkflowExecutionError) as exc:
                checks.append(_check("L1", "blocked", "OWNER_CHECK_FAILED", str(exc)[:600], **details))
                continue
            if ready:
                checks.append(_check("L1", "passed", "MODEL_OWNER_CHECKED",
                                     "Declared model files are present. Fit identity and sample are checked at execution.",
                                     **details))
                continue
        if kind == "report_evidence" and not item.depends_on:
            references = any(spec.get(key) for key in ("result_refs", "specification_curve", "research_review"))
            checks.append(_check("L1", "deferred", "REPORT_EVIDENCE_PENDING",
                                 "Check saved evidence against the selected run." if references else
                                 "Bind earlier results or verify report sources before an analysis delivery.", **details))
            continue
        if source is not None or uses_recipe or kind in {"model_binding", "percentile_evidence", "report_evidence"}:
            checks.append(_check("L1", "deferred", "UPSTREAM_SOURCE_PENDING",
                                 "Bindings checked. The referenced input or model evidence is still needed.", **details))
            continue
        if kind != "pack_parameters" and (
                frame is None or (not require_sample and kind not in {"native_size_limit", "adapter_columns"}
                                  and frame.size > SOURCE_CHECK_CELLS
                                  and not (direct and kind == "group_limit_if_applicable"))):
            if frame is not None and kind in {"test_validator", "adapter_columns"}:
                try:
                    check_frame_size(frame, op)
                except ValueError as exc:
                    checks.append(_check("L1", "blocked", "OWNER_CHECK_FAILED", str(exc), **details))
                    continue
            checks.append(_check("L1", "deferred", "SOURCE_CHECK_DEFERRED",
                                 "This dataset is outside the bounded source scope of plan preflight.", **details))
            continue
        message = None
        try:
            column = automatic_exploration_group(op, spec)
            if column is not None and column in frame:
                if column not in groups_checked:
                    check_exploration_groups(frame, column)
                    groups_checked.add(column)
                message = "Automatic grouping is within the registered group limit."
            elif kind == "source_bindings" and not spec.get("by_group") and all(column in frame for column in bound):
                message = contract.check_source(frame, spec)
            elif kind in {"transform_input", "secondary_source"}:
                right = None
                if kind == "secondary_source":
                    from .research_history import registered_secondary_frame

                    right = registered_secondary_frame(project_root, spec, cache)
                if kind == "secondary_source" and right is None:
                    checks.append(_check("L1", "deferred", "SECONDARY_SOURCE_PENDING",
                                         "The registered second input is required for schema and key checks.", **details))
                    continue
                impact = contract.check_transform(frame, spec, right)
                if impact:
                    details["impact"] = impact
                    message = describe_impact(impact)
                else:
                    message = "The source bindings passed the transformation's declared input checks."
            elif kind == "pack_parameters":
                contract.pack.check_bounded_input(None, request)
                checks.append(_check("L1", "passed", "PARAMETERS_CHECKED",
                                     "The parameter-only operation accepted the declared design.", **details))
                continue
            elif kind == "pack_validator":
                contract.pack.check_bounded_input(frame, request)
                message = "The pack's declared input checks passed. Additional checks may run during execution."
            elif direct and kind not in {"native_size_limit", "test_validator", "adapter_columns"}:
                check_test_bindings(frame, op, spec)
                if declaration.produces_model_branches and not spec.get("by_group"):
                    check_model_bindings(frame, spec)
                continue
            elif (kind in {"test_validator", "adapter_columns"} and not spec.get("by_group")
                  and all(column in frame for column in bound)):
                adapter.preflight(frame, request)
                if group := request["options"].get("by_group"):
                    from ..combinators.by_group import check_group_cardinality

                    if group not in groups_checked:
                        check_group_cardinality(frame, group)
                        groups_checked.add(group)
                    checks.append(_check("L1", "deferred", "GROUP_INPUTS_PENDING",
                                         "The grouping column is valid. Assess each group on its own rows at execution.",
                                         **details))
                    continue
                message = check_test_bindings(frame, op, request) or (
                    "The adapter accepted the input dimensions and column roles. Estimability is checked at execution.")
                if kind == "test_validator":
                    if refusal := assess_test_inputs(frame, request):
                        alternatives = refusal.get("alternatives", [])
                        problem = refusal["reason"] + named_alternatives(alternatives)
                        checks.append(_check("L1", "deferred", "METHOD_NOT_APPLICABLE", problem,
                                             incompatible_columns=refusal.get("incompatible_columns", []),
                                             alternatives=alternatives, **details))
                        continue
                    message = "The test family's data validator accepted the bound parameters and source values."
            elif kind == "native_size_limit":
                check_native_input(op, spec, frame, project_root)
                message = "The native operation's size policy accepted the bound parameters and row count."
            elif kind == "family_dependent":
                message = contract.model_preflight(frame, spec)
        except (ValueError, OperationValidationError) as exc:
            checks.append(_check("L1", "blocked", "OWNER_CHECK_FAILED", str(exc)[:600], **details))
            continue
        if message is not None:
            checks.append(_check("L1", "passed", "OWNER_CHECK_PASSED", message, **details))
        else:
            checks.append(_check("L1", "deferred", "OWNER_CHECK_UNAVAILABLE",
                                 "This operation has no supported pre-execution data check here.", **details))
    return original_columns
