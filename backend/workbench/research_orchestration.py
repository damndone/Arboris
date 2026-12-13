"""Compile ordered research goals using the live Workbench declarations."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import Any, Literal, NamedTuple, NotRequired

from jsonschema import Draft202012Validator
from typing_extensions import TypedDict

from .agent.branch_spec import FROZEN_BRANCH_FIELDS, FROZEN_STEP_FIELDS, branch_covariance
from .agent.plans import MAX_STEPS
from .agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS as STEPS, validate_workflow_steps
from .contracts.common.errors import OperationValidationError
from .contracts.model.family import MODEL_FAMILY_CONTRACTS
from .services.operation_catalog import DEDICATED_ROUTES
from .services.operation_presentation import present


class ResearchCapability(TypedDict):
    id: str
    title: str
    route: Literal["workflow", "model", "dedicated", "proposal", "container"]
    reason: NotRequired[str]
    summary: NotRequired[str]
    schema: NotRequired[dict[str, Any]]
    requirements: NotRequired[dict[str, Any]]


class CapabilityPage(TypedDict):
    items: list[ResearchCapability]
    total: int


COMPOSE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["design", "goals"],
    "properties": {"design": {"const": "compose"}, "goals": {
        "type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": {
            "type": "object", "additionalProperties": False, "required": ["capability", "bindings"],
            "properties": {"capability": {"type": "string", "minLength": 1}, "bindings": {"type": "object"},
                           "from": {"type": "array", "minItems": 1, "uniqueItems": True,
                                    "items": {"type": "integer", "minimum": 1}}}}}},
}
_ROUTES = {row[0]: row[-1] for row in DEDICATED_ROUTES}
_TARGETS = {row[0]: row[-2] for row in DEDICATED_ROUTES}
_MODEL_CONTEXT = frozenset(key for family in MODEL_FAMILY_CONTRACTS.values() for key in family.context_spec_fields)
_BRANCH_ONLY = FROZEN_BRANCH_FIELDS - FROZEN_STEP_FIELDS


class _Capability(NamedTuple):
    name: str
    route: str
    reason: str | None = None

    @property
    def operation(self):
        if self.reason:
            raise OperationValidationError(f"{self.name}: {self.reason}")
        return "model.genesis" if self.route == "model" else self.name

    @property
    def step(self):
        return STEPS.get(self.name if self.reason else self.operation)

    def describe(self, *, detail=False, needle=""):
        step = self.step
        summary = step.summary.partition("Example spec:")[0].strip() if step else self.reason
        title = present(self.name, summary)["name"]
        if needle and needle not in f"{self.name} {title} {summary}".casefold():
            return None
        row = {"id": self.name, "title": title, "route": self.route}
        if self.reason:
            row["reason"] = self.reason
        if detail:
            row["summary"] = summary
            if self.name in _ROUTES:
                row["requirements"] = {"surface": _ROUTES[self.name], "targets": list(_TARGETS[self.name])}
            elif not self.reason:
                row["schema"] = _binding_schema(self)
                row["requirements"] = _requirements(self.operation, step)
        return row


def _resolve(name):
    contract = STEPS.get(name)
    if contract:
        if contract.risk_level == "high" and (name in _ROUTES or not contract.produces_model_branches):
            return _Capability(name, "dedicated", "Use the authorized " + _ROUTES.get(name, "extension") + " gateway.")
        return _Capability(name, "workflow")
    if name.startswith("model.") and name[6:] in MODEL_FAMILY_CONTRACTS:
        return _Capability(name, "model")
    if name == "operation.multi_step":
        return _Capability(name, "container", "Compose goals here. A workflow cannot be nested inside another.")
    if name in _ROUTES:
        return _Capability(name, "dedicated", "Use the existing " + _ROUTES[name] + " interface and its permissions.")
    return _Capability(name, "proposal", "Use the standalone proposal and its confirmation flow.")


def _registered(method):
    if method.route != "proposal":
        return True
    from .agent.operations import OperationRegistry

    return method.name in OperationRegistry().operation_ids()


def _require(name):
    method = _resolve(name)
    if not _registered(method):
        raise OperationValidationError(f"Unknown capability {name}. Select a registered method.")
    return method


def operation_for(name):
    return _require(name).operation


def research_selection(name, policies):
    """Resolve one declared design or method, publishing bindings only after checking its steps."""
    from .research_actions import workflow_allowed
    from .research_intents import DESIGNS, design_contract

    design = DESIGNS.get(name)
    method = None if design else _require(name)
    steps = design.required_operations if design else (method.operation,)
    if not workflow_allowed(steps, policies):
        raise PermissionError("Project permission required to compose this operation.")
    if design:
        return steps, {"research_capability": design_contract(name), "intent_template": {"design": name},
                       "use": "Fill intent fields from research_capability.schema. Submit only source and intent."}
    return steps, {"research_capability": method.describe(detail=True)}


def _binding_schema(method):
    name, operation, contract = method.name, method.operation, method.step
    schema = contract.to_schema()
    props = schema["properties"]
    required = set(schema["required"])
    if name == operation and contract.produces_model_branches:
        for key in _BRANCH_ONLY:
            props.pop(key, None)
    if name != operation:
        family = MODEL_FAMILY_CONTRACTS[name[6:]]
        excluded = _MODEL_CONTEXT.difference(family.context_spec_fields)
        for key in ("branches", "model_family", *family.forbidden_spec_fields, *excluded):
            props.pop(key, None)
            required.discard(key)
        for key, supported in (("categorical", family.allows_categorical_terms),
                               ("polynomials", family.allows_polynomial_terms),
                               ("model_options", family.model_options_fields),
                               ("covariance", family.allows_covariance)):
            if not supported:
                props.pop(key, None)
        column = {"type": "string", "minLength": 1, "x-column": True}
        if family.allows_covariance:
            props["covariance"]["enum"] = list(family.genesis_covariances)
            if family.clustered_rerun:
                props["covariance"]["description"] = (
                    "For clustered inference inspect model.rerun on a conventional fit. "
                    "Adding fixed effects changes the specification."
                )
            elif not family.supports_clustering:
                props["covariance"]["description"] = "No cluster column is supported. Preserve the requested inference."
        for key in family.column_spec_fields:
            if key in family.required_column_lists:
                props[key].update(type="array", minItems=1, items=column, uniqueItems=True)
                required.add(key)
            else:
                props[key].update(column)
            if key in family.fixed_effect_fields:
                props[key]["description"] = "Adds fixed effects. Predictors must vary within these groups."
        if family.column_variants:
            field, variants = family.column_variants
            required.add(field)
            schema["oneOf"] = [{"properties": {field: {"const": value}}, "required": list(keys)}
                               for value, keys in variants]
        if family.model_options_fields:
            options = props["model_options"]
            options["properties"] = {k: column if k in family.model_options_column_fields else {}
                                     for k in family.model_options_fields}
            if family.model_option_schema:
                options["properties"].update(family.model_option_schema())
            options["additionalProperties"] = False
            if family.model_options_required_fields:
                options["required"] = list(family.model_options_required_fields)
                required.add("model_options")
        props.update(outcome=column, predictors={"type": "array", "items": column,
                     "uniqueItems": True, "minItems": int(family.requires_nonempty_predictors)})
        required.update(("outcome", "predictors"))
        if family.required_spec_field_mode == "all":
            required.update(family.required_spec_fields)
        elif family.required_spec_fields:
            schema["anyOf"] = [{"required": [key]} for key in family.required_spec_fields]
    if len(contract.field_enums.get("input_mode", ())) == 1:
        props.pop("input_mode")
        required.discard("input_mode")
    roles = props.get("column_bindings", {}).get("properties")
    if roles is not None and not props.keys() & roles.keys():
        fields = props.pop("column_bindings")
        required.discard("column_bindings")
        required.update(fields.get("required", []))
        props.update(roles)
    for field in contract.model_reference_fields:
        props[field] = {"oneOf": [props[field], {"type": "integer", "minimum": 1, "title": "Earlier goal number"}]}
        if len(contract.model_reference_fields) == 1:
            required.discard(field)
            props[field]["description"] = "Existing model or earlier goal number. Omit only for a unique earlier model."
    if contract.reference_resolver_key == "workflow.model_branch":
        required.discard("branch_id")
        props["branch_id"]["description"] = "Required only when the selected producer has multiple branches."
    schema["required"] = sorted(required)
    return schema


def compose_roles(names):
    """Project the actual binding contract beside a detailed step lookup, without duplicating its options."""
    roles = {}
    for name in sorted(names):
        method = _resolve(name)
        if method.reason:
            return {}
        operation, step = method.operation, method.step
        schema = _binding_schema(method)
        required = schema["required"]
        roles[name] = {"required": required, "optional": sorted(schema["properties"].keys() - set(required))}
        minimums = {key: schema["properties"][key]["minItems"] for key in required
                    if schema["properties"][key].get("minItems")}
        if minimums:
            roles[name]["minimum_items"] = minimums
        if operation != name:
            roles[name]["step_operation_id"] = operation
        if step.produces_dataset:
            roles[name]["produces_dataset"] = step.produced_dataset_kind
        if step.consumes_input_frame:
            roles[name]["consumes_frame"] = True
    return roles


def capability_patch(intent, policies):
    """Move a declared capability into one compose goal without filling or echoing model-supplied values."""
    from .research_actions import workflow_allowed

    name = intent["design"]
    method = _resolve(name)
    if method.reason:
        return None
    operation = method.operation
    if not workflow_allowed([operation], policies):
        return None
    schema = _binding_schema(method)
    bindings = {key: value for key, value in intent.items() if key != "design"}
    nested = "column_bindings" in bindings and "column_bindings" not in schema["properties"]
    if nested:
        columns = bindings.pop("column_bindings")
        roles = STEPS[operation].field_schemas.get("column_bindings", {}).get("properties", {})
        if not isinstance(columns, dict) or not columns or columns.keys() - roles.keys() or columns.keys() & bindings.keys():
            return None
    else:
        columns = {}
    if "goals" in bindings or bindings.keys() - schema["properties"].keys():
        return None
    try:
        goal_steps({"design": "compose", "goals": [{"capability": name, "bindings": {**bindings, **columns}}]})
    except OperationValidationError:
        return None
    dest = "/intent/goals/0/bindings"
    patch = [{"op": "replace", "path": "/intent/design", "value": "compose"},
             {"op": "add", "path": "/intent/goals", "value": [{"capability": name, "bindings": {}}]}]
    if nested:
        patch.append({"op": "move", "from": "/intent/column_bindings", "path": dest})
    for field in sorted(bindings):
        token = field.replace("~", "~0").replace("/", "~1")
        patch.append({"op": "move", "from": f"/intent/{token}", "path": f"{dest}/{token}"})
    return patch


def input_limits(operation):
    from .agent.workflow_capability_adapters import get_workflow_capability_adapter
    from .statistical_tests import TEST_FAMILIES

    step = STEPS.get(operation)
    if not step:
        return {}
    key = step.capability_adapter
    limits = get_workflow_capability_adapter(key).input_limits() if key else {}
    if operation.startswith("test.") and (family := TEST_FAMILIES.get(operation[5:])):
        limits.update(family.input_limits)
    return limits


def _requirements(operation, step):
    from .agent.permissions import request_for_operation
    from .agent.plan_preflight import input_check_kind

    request = request_for_operation(operation, {}, risk_level=step.risk_level)
    data = {"permission": request.permission_class.value, "confirmation": step.confirmation_policy,
            "input_check": input_check_kind(operation), "consumes_frame": step.consumes_input_frame}
    data.update(input_limits(operation))
    if step.produced_dataset_kind:
        data["produces_dataset"] = step.produced_dataset_kind
    if step.accepted_dataset_kinds:
        data["accepted_datasets"] = list(step.accepted_dataset_kinds)
    if step.produces_model_branches:
        data["produces_models"] = True
    if step.model_reference_fields:
        data["model_roles"] = list(step.model_reference_fields)
    if step.accepted_model_families:
        data["model_families"] = list(step.accepted_model_families)
    if step.accepted_model_covariances:
        data["model_covariances"] = list(step.accepted_model_covariances)
    if step.required_polynomial_degree:
        data["linear_and_polynomial_degree"] = step.required_polynomial_degree
    if step.percentile_inputs:
        data["requires_percentiles_for"] = step.percentile_inputs
    if step.proposal_notes:
        data["constraints"] = dict(step.proposal_notes)
    return data


def capability_page(*, query="", offset=0, capability=None) -> CapabilityPage:
    """Return lightweight navigation or one selected binding contract, never project values."""
    from .agent.operations import OperationRegistry

    if type(offset) is not int or offset < 0:
        raise ValueError("Use a nonnegative offset.")
    if capability is None:
        names = set(STEPS) | {f"model.{name}" for name in MODEL_FAMILY_CONTRACTS} | _ROUTES.keys()
        names.update(OperationRegistry().operation_ids())
        methods = map(_resolve, sorted(names))
    else:
        selected = _resolve(capability)
        methods = (selected,) if _registered(selected) else ()
    rows = []
    needle = query.strip().casefold()
    for method in methods:
        if row := method.describe(detail=capability is not None, needle=needle):
            rows.append(row)
    return {"items": rows[offset:offset + 20], "total": len(rows)}


def validate_bindings(schema, obj):
    error = next(Draft202012Validator(schema).iter_errors(obj), None)
    if error:
        hint = error.schema.get("description") if error.validator == "minItems" else None
        raise OperationValidationError(f"{error.json_path}: {error.message}" + (f". {hint}" if hint else ""))


def _spec(goal, number):
    name = goal["capability"]
    method = _require(name)
    operation, contract = method.operation, method.step
    fields = deepcopy(goal["bindings"])
    validate_bindings(_binding_schema(method), fields)
    if name != operation:
        branch = {"branch_id": f"fit{number}", **{k: fields.pop(k) for k in sorted(_BRANCH_ONLY) if k in fields}}
        fields.update(model_family=name[6:], branches=[branch])
    modes = contract.field_enums.get("input_mode", ())
    if len(modes) == 1:
        fields["input_mode"] = modes[0]
    roles = contract.field_schemas.get("column_bindings", {}).get("properties")
    if roles is not None and not contract.fields.keys() & roles.keys():
        fields["column_bindings"] = {key: fields.pop(key) for key in roles if key in fields}
    return operation, fields


def verify_single_source(intent):
    """MCP may propose only operations bound to its selected dataset and plan-local inputs."""
    validate_bindings(COMPOSE_SCHEMA, intent)
    for i, goal in enumerate(intent["goals"], 1):
        operation, spec = _spec(goal, i)
        if STEPS[operation].reference_resolver_key == "workflow.step_artifacts":
            raise OperationValidationError("Review report sources in Workbench.")
        stack = [spec]
        while stack:
            obj = stack.pop()
            if isinstance(obj, list):
                stack.extend(obj)
            elif isinstance(obj, dict):
                for key, value in obj.items():
                    if obj is spec and key in STEPS[operation].model_reference_fields and type(value) is int:
                        continue
                    if key in {"run_id", "artifact_id", "node_id", "ref", "path", "source", "project_root"} or (
                            key.endswith(("_run_id", "_artifact_id", "_node_id", "_ref", "_refs", "_path"))):
                        raise OperationValidationError("Use only the selected dataset and local dependencies.")
                    stack.append(value)


def _bind_model(previous, upstream, contract, spec, role, dependencies):
    from .agent.postestimation_steps import model_step_reference

    ref = spec.get(role)
    available = upstream or previous
    branch_id = spec.get("branch_id")
    if type(ref) is int:
        if not 1 <= ref <= len(previous):
            raise OperationValidationError("Use an earlier model goal number.")
        available = [previous[ref - 1]]
    elif role != "branch_id" and ref is not None:
        binding = model_step_reference(ref)
        if binding is None:
            return
        producer_id, branch_id = binding
        available = [item for item in previous if item["step_id"] == producer_id]
    candidates = [(item, branch) for item in available if STEPS[item["operation_id"]].produces_model_branches
                  for branch in item["spec"]["branches"] if branch_id is None or branch.get("branch_id") == branch_id]
    if len(candidates) != 1:
        raise OperationValidationError("Select one earlier model with from or bind each model role explicitly.")
    producer, branch = candidates[0]
    if upstream and producer not in upstream:
        raise OperationValidationError("The referenced model must be among the goals selected with from.")
    model = producer["spec"]
    family = model["model_family"]
    if contract.accepted_model_families and family not in contract.accepted_model_families:
        raise OperationValidationError(f"{family} is incompatible. Supported models: {', '.join(contract.accepted_model_families)}.")
    if contract.accepted_model_covariances:
        covariance = branch_covariance(model, branch, MODEL_FAMILY_CONTRACTS[family])
        if covariance not in contract.accepted_model_covariances:
            raise OperationValidationError(f"{covariance} is incompatible. Required covariance: "
                                           + ", ".join(contract.accepted_model_covariances))
    if degree := contract.required_polynomial_degree:
        column = spec["column"]
        if column not in branch["predictors"] or not any(
                item["column"] == column and item["degree"] == degree for item in branch.get("polynomials", ())):
            raise OperationValidationError(f"The model needs a linear term and a degree-{degree} polynomial for {column}.")
    if contract.consumes_input_frame:
        if "source" in spec and spec["source"] != model.get("source"):
            raise OperationValidationError("Use the same dataset as the producing model.")
        if "source" in model:
            spec["source"] = dict(model["source"])
    producer_id = producer["step_id"]
    if producer_id not in dependencies:
        dependencies.append(producer_id)
    spec[role] = branch["branch_id"] if role == "branch_id" else f"step:{producer_id}:{branch['branch_id']}"


def _bind_percentiles(previous, upstream, contract, spec, dependencies):
    sources = {item["step_id"]: item for item in previous}
    requested = {r["source_column"] for r in spec[contract.percentile_inputs]}
    pending = list(upstream or previous)
    seen = set()
    eligible = []
    while pending:
        item = pending.pop()
        if item["step_id"] in seen:
            continue
        seen.add(item["step_id"])
        candidate = item["spec"]
        output = STEPS[item["operation_id"]].percentile_output
        if output and candidate.get("operation") == output:
            eligible.append(item)
        pending.extend(sources[key] for key in item["depends_on"])
    if len(eligible) != 1:
        raise OperationValidationError("Select one detailed summary with percentile evidence using from.")
    source, = eligible
    selected = source["spec"].get("selected_columns")
    if "source" in source["spec"] and "source" not in spec:
        spec["source"] = dict(source["spec"]["source"])
    if (selected and not requested.issubset(selected) or spec.get("threshold_source", source["step_id"]) != source["step_id"]
            or source["spec"].get("source") != spec.get("source")):
        raise OperationValidationError("Bind the requested percentiles to a matching summary and dataset.")
    if not dependencies:
        dependencies.append(source["step_id"])


def _dataset_source(previous, datasets):
    """Follow only explicit frame edges, even if the goals also have ordering dependencies."""
    if len(datasets) == 1:
        return datasets[0]["step_id"]
    pending = {item["step_id"] for item in datasets}
    terminal = current = next(item["step_id"] for item in reversed(previous) if item["step_id"] in pending)
    for item in reversed(previous):
        if item["step_id"] == current:
            pending.discard(current)
            if not pending:
                return terminal
            current = item["spec"].get("source", {}).get("from_step")
    raise OperationValidationError(
        "Select a single upstream dataset for this goal. If the transforms are sequential, "
        "bind each transform to its input goal with from."
    )


def _bind_inputs(previous, goal, contract, spec):
    selected = goal.get("from", [])
    if any(type(n) is not int or n > len(previous) for n in selected):
        raise OperationValidationError("Use one-based references to earlier goals only.")
    upstream = [previous[n - 1] for n in selected]
    dependencies = [item["step_id"] for item in upstream]
    datasets = [item for item in upstream if STEPS[item["operation_id"]].produces_dataset]
    if datasets and contract.consumes_input_frame:
        spec["source"] = {"from_step": _dataset_source(previous, datasets), "output": "produced_dataset"}
    if contract.reference_resolver_key == "workflow.model_branch":
        _bind_model(previous, upstream, contract, spec, "branch_id", dependencies)
    for field in contract.model_reference_fields:
        _bind_model(previous, upstream, contract, spec, field, dependencies)
    if contract.percentile_inputs:
        _bind_percentiles(previous, upstream, contract, spec, dependencies)
    if contract.reference_resolver_key == "workflow.step_artifacts" and dependencies:
        if "required_steps" in spec and spec["required_steps"] != dependencies:
            raise OperationValidationError("Report inputs must agree with the selected goals.")
        spec["required_steps"] = list(dependencies)
    return dependencies


class GoalBindingError(OperationValidationError):
    def __init__(self, index, name, error):
        self.index = index
        super().__init__(f"Goal {index} ({name}): {error}")


def goal_steps(intent, *, available_columns=None):
    """Resolve declared roles and validate the whole graph without reading or executing a dataset."""
    from .agent.workflow import WorkflowExecutionError

    validate_bindings(COMPOSE_SCHEMA, intent)
    planned = []
    for index, goal in enumerate(intent["goals"], 1):
        try:
            op, spec = _spec(goal, index)
            dependencies = _bind_inputs(planned, goal, STEPS[op], spec)
        except (OperationValidationError, WorkflowExecutionError, KeyError, TypeError, AttributeError) as exc:
            raise GoalBindingError(index, goal["capability"], exc) from exc
        planned.append({"operation_id": op, "step_id": f"goal{index}", "spec": spec, "depends_on": dependencies})
    return validate_workflow_steps(planned, available_columns=available_columns)


def compile_goals(intent, frame, *, project_root=None):
    """Bind a DAG to the original frame. Never select an estimator or an ambiguous producer."""
    from .agent.plan_preflight import check_workflow_inputs

    try:
        steps = goal_steps(intent, available_columns=list(frame.columns))
    except GoalBindingError as exc:
        raise OperationValidationError(str(exc)) from exc
    checks = []
    columns = check_workflow_inputs([SimpleNamespace(**s) for s in steps], frame, checks, project_root=project_root)
    limits = []
    for item in checks:
        message = f"{item['workflow_step_id']} ({item['operation_id']}) {item['status']}: {item['message']}"
        if item["status"] == "blocked":
            raise OperationValidationError(message)
        limits.append(message)
    research = {"intent": deepcopy(intent), "assumptions": limits,
                "input_checks": [{"step_id": c["workflow_step_id"], "status": c["status"], "code": c["code"]}
                                 for c in checks]}
    return steps, research, {key: str(frame[key].dtype) for key in sorted(columns) if key in frame}
