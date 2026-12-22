"""Compile ordered research goals using the live Workbench declarations."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import Any, Literal, NamedTuple, NotRequired

from jsonschema import Draft202012Validator
from typing_extensions import TypedDict

from .research_specifications import (
    STANDALONE_OPERATIONS,
    FAMILY_STEP_TARGET, FROZEN_BRANCH_FIELDS, FROZEN_STEP_FIELDS, MAX_STEPS, model_step_reference, percentile_producer,
)
from .contracts.workflow.graph import validate_workflow_steps
from .contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS as STEPS
from .contracts.common.errors import OperationValidationError, WorkflowExecutionError
from .contracts.common.list_form import list_form_hint
from .contracts.model.family import MODEL_FAMILY_CONTRACTS
from .services.operation_catalog import dedicated_bindings, research_contract, research_requirements
from .services.operation_presentation import present, review_step
from .services.workflow_capability_registry import validation_only_reason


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
_ROUTES = dedicated_bindings()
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
        return FAMILY_STEP_TARGET if self.route == "model" else self.name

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
                route = _ROUTES[self.name]
                row["requirements"] = {"surface": route["execution"]["surface"], "targets": list(route["target_requirements"])}
            elif not self.reason:
                row["schema"] = _binding_schema(self)
                row["requirements"] = research_requirements(self.operation)
        return row


def _resolve(name):
    contract = STEPS.get(name)
    if contract:
        if reason := validation_only_reason(name, contract):
            return _Capability(name, "dedicated", reason)
        if contract.gateway_required or (
            contract.risk_level == "high" and (name in _ROUTES or not contract.produces_model_branches)
        ):
            surface = _ROUTES[name]["execution"]["surface"] if name in _ROUTES else "extension"
            return _Capability(name, "dedicated", f"Use the authorized {surface} gateway.")
        return _Capability(name, "workflow")
    if name.startswith("model.") and name[6:] in MODEL_FAMILY_CONTRACTS:
        return _Capability(name, "model")
    if name == "operation.multi_step":
        return _Capability(name, "container", "Compose goals here. A workflow cannot be nested inside another.")
    if name in _ROUTES:
        surface = _ROUTES[name]["execution"]["surface"]
        return _Capability(name, "dedicated", f"Use the existing {surface} interface and its permissions.")
    return _Capability(name, "proposal", "Use the standalone proposal and its confirmation flow.")


def _registered(method):
    return method.route != "proposal" or method.name in STANDALONE_OPERATIONS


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
                       "use": "Write its steps (" + ", ".join(steps) + ") in operation.multi_step changes.steps; "
                              "contract.step_vocabulary gives each spec."}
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
            if family.clustered_rerun and "clustered" not in family.genesis_covariances:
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
    if "options" in props:
        from .services.pack_registry import source_option_schema

        props["options"] = source_option_schema(operation, props["options"])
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
    return research_contract(operation).limits() if operation in STEPS else {}


def capability_page(*, query="", offset=0, capability=None) -> CapabilityPage:
    """Return lightweight navigation or one selected binding contract, never project values."""
    if type(offset) is not int or offset < 0:
        raise ValueError("Use a nonnegative offset.")
    if capability is None:
        names = set(STEPS) | {f"model.{name}" for name in MODEL_FAMILY_CONTRACTS} | _ROUTES.keys()
        names.update(STANDALONE_OPERATIONS)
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


def validate_bindings(schema, obj, *, path=""):
    from .refusals import refuse

    error = next(Draft202012Validator(schema).iter_errors(obj), None)
    if error:
        hint = error.schema.get("description") if error.validator == "minItems" else None
        if correction := list_form_hint(error):
            raise OperationValidationError(f"{error.json_path}: {correction}, a list; {error.message}")
        field = path + error.json_path[1:]
        message = error.message
        values = error.validator_value if error.validator == "enum" else None
        if choice := _discriminated_choice(error):
            message, key, values = choice
            field += "." + key
        text = f"{error.json_path}: {message}" + (f". {hint}" if hint else "")
        if values and field:
            raise refuse(OperationValidationError, text, field=field.removeprefix("."), choices=values)
        raise OperationValidationError(text)


def _discriminated_choice(error):
    """A oneOf whose branches each fix one field to a constant, said as that field's choices and what each needs.

    Live explore7 did_2x2 on 7ec8faae0: did_mode "twfe" got "is not valid under any of the given schemas" twice and
    the model left model.did.
    """
    if error.validator != "oneOf" or not isinstance(error.instance, dict):
        return None
    choices = []
    for branch in error.validator_value:
        fixed = [(key, rule["const"]) for key, rule in (branch.get("properties") or {}).items()
                 if isinstance(rule, dict) and "const" in rule]
        if len(fixed) != 1:
            return None
        choices.append((*fixed[0], list(branch.get("required") or ())))
    if len({key for key, _, _ in choices}) != 1:
        return None
    key = choices[0][0]
    given = error.instance.get(key)
    for _, value, needed in choices:
        if type(value) is type(given) and value == given:
            missing = [field for field in needed if field not in error.instance]
            return (f"{key} {given!r} also needs {', '.join(missing)}", key, None) if missing else None
    message = (f"{key} is one of " + "; ".join(f"{value} (with {', '.join(needed)})" if needed else str(value)
                                               for _, value, needed in choices) + f"; got {given!r}")
    return message, key, [value for _, value, _ in choices]


def _spec(goal, number):
    method = _require(goal["capability"])
    fields = deepcopy(goal["bindings"])
    validate_bindings(_binding_schema(method), fields, path=f"intent.goals[{number - 1}].bindings")
    return _compiled(method, fields, f"fit{number}")


def _compiled(method, fields, branch_id):
    operation, contract = method.operation, method.step
    if method.name != operation:
        branch = {"branch_id": branch_id, **{k: fields.pop(k) for k in sorted(_BRANCH_ONLY) if k in fields}}
        fields.update(model_family=method.name[6:], branches=[branch])
    modes = contract.field_enums.get("input_mode", ())
    if len(modes) == 1:
        fields["input_mode"] = modes[0]
    roles = contract.field_schemas.get("column_bindings", {}).get("properties")
    if roles is not None and not contract.fields.keys() & roles.keys():
        fields["column_bindings"] = {key: fields.pop(key) for key in roles if key in fields}
    return operation, fields


def family_step(operation_id, spec, label, *, path="spec"):
    """A model family named as a workflow step and written flat, as the model.genesis step it declares.

    model.ols with {outcome, predictors, covariance, ...} is model.genesis with model_family ols and one
    branch named after the step. The flat schema holds only the fields that family accepts, so a field
    of another family, or a family option left out, is refused with the accepted set before anything
    runs. Returns None for any other operation.
    """
    if not isinstance(operation_id, str) or operation_id in STEPS or not operation_id.startswith("model."):
        return None
    method = _resolve(operation_id)
    if method.route != "model" or not isinstance(spec, dict):
        return None
    fields = {key: deepcopy(value) for key, value in spec.items() if key != "source"}
    schema = _binding_schema(method)
    try:
        validate_bindings(schema, fields, path=path)
    except OperationValidationError as exc:
        raise OperationValidationError(f"workflow step {label} ({operation_id}): {exc}. {_takes(schema)}") from exc
    _, compiled = _compiled(method, fields, str(label))
    if "source" in spec:
        compiled["source"] = deepcopy(spec["source"])
    return FAMILY_STEP_TARGET, compiled


def _takes(schema):
    optional = ", ".join(sorted(schema["properties"].keys() - set(schema["required"])))
    options = schema["properties"].get("model_options", {})
    named = options.get("required") or ()
    return (f"It takes {', '.join(schema['required'])}" + (f"; optionally {optional}" if optional else "")
            + (f". model_options requires {', '.join(named)} and accepts {', '.join(options['properties'])}"
               if named else "") + ".")


def family_steps():
    """The model families a workflow step can name, each compiled to model.genesis."""
    return tuple(sorted(f"model.{name}" for name in MODEL_FAMILY_CONTRACTS
                        if f"model.{name}" not in STEPS and _resolve(f"model.{name}").route == "model"))


def family_step_contract(operation_id):
    """The flat declaration a family step is written in, for inspect_operation_contract."""
    method = _resolve(operation_id)
    schema = _binding_schema(method)
    return {"summary": f"Estimate one {operation_id[6:]} model; compiled to model.genesis with one branch named "
                       "after the step (its model is step:<step_id>:<step_id>).",
            "required": schema["required"], "spec_schema": schema}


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
    source = percentile_producer(sources, upstream or previous, contract, spec, contracts=STEPS, bind=True)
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
    return validate_workflow_steps(_bind_goals(intent), available_columns=available_columns)


def _bind_goals(intent):
    validate_bindings(COMPOSE_SCHEMA, intent)
    planned = []
    for index, goal in enumerate(intent["goals"], 1):
        try:
            op, spec = _spec(goal, index)
            dependencies = _bind_inputs(planned, goal, STEPS[op], spec)
        except (OperationValidationError, WorkflowExecutionError, KeyError, TypeError, AttributeError) as exc:
            raise GoalBindingError(index, goal["capability"], exc) from exc
        planned.append({"operation_id": op, "step_id": f"goal{index}", "spec": spec, "depends_on": dependencies})
    return planned


class ResearchOperation(NamedTuple):
    """The reviewed graph and source requirements shared by every adapter."""

    steps: list[dict]
    research: dict
    column_types: dict[str, str]

    def preconditions(self):
        return {"research": self.research, "design_column_types": self.column_types}

    def effects(self):
        return [review_step(step["operation_id"], step["spec"], STEPS[step["operation_id"]].summary)[1]
                for step in self.steps]


def compile_goals(intent, frame, *, project_root=None, target=None):
    """Bind a DAG to the original frame. Never select an estimator or an ambiguous producer."""
    try:
        steps = _bind_goals(intent)
    except GoalBindingError as exc:
        raise OperationValidationError(str(exc)) from exc
    return review_operation(deepcopy(intent), steps, frame, project_root=project_root, target=target)


def review_operation(intent, steps, frame, *, project_root, target, assumptions=None, roles=None,
                     require_sample=False) -> ResearchOperation:
    from .research_contracts import reject_blocked_inputs
    from .services.operation_catalog import check_workflow_inputs

    from .services.pack_registry import bind_source_options

    normalized = validate_workflow_steps(bind_source_options(steps, frame), available_columns=list(frame.columns))
    checks = []
    columns = check_workflow_inputs([SimpleNamespace(**s) for s in normalized], frame, checks,
                                    project_root=project_root, target=target, require_sample=require_sample)
    reject_blocked_inputs(checks)
    if assumptions is None:
        assumptions = [f"{c['workflow_step_id']} ({c['operation_id']}) {c['status']}: {c['message']}" for c in checks]
    research = {"intent": intent, "assumptions": assumptions,
                "input_checks": [{"step_id": c["workflow_step_id"], "status": c["status"], "code": c["code"]}
                                 for c in checks]}
    bound = sorted(columns) if roles is None else roles
    return ResearchOperation(normalized, research, {key: str(frame[key].dtype) for key in bound if key in frame})
