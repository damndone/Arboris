"""Translate conversation inputs and publish the registered proposal tools."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
from typing import Any

from ..contracts.workflow.contracts import proposal_schema
from ..research_specifications import EXPORTS
from ..services.operation_definitions import (
    OperationRecordTransitionError, UnknownOperationError, OperationDefinition, RERUN_OPERATIONS,
    SERVER_BOUND_CONTEXT, is_rerun_operation, is_workflow_step_only,
)
from ..services.operation_schemas import model_rerun_change_fields
from ..services.operation_registry import OperationRegistry as WorkbenchOperationRegistry
from ..repository.operation_records import OperationRecord, OperationRecordStore


_BOUND_IDENTITY = ("node_hash", "forest_node_key")
#: Operations whose canonicalization also binds the node's artifact_id.
_ARTIFACT_BOUND = frozenset({"operation.multi_step", "data.columns.cast"})


_IDENTITY_FIELDS = ("artifact_id", "node_hash", "forest_node_key")


def normalize_operation_target(registry: "OperationRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """Identity in a proposal target that this operation does not use is dropped, not refused.

    ``node_id`` names the node the way node reads do; it means ``node_ref``.
    """
    from .tools import tool_note

    target = arguments.get("target")
    if not isinstance(target, dict):
        return _normalize_steps(_with_known_version(registry, arguments))
    target = dict(target)
    source = arguments.get("source")
    if isinstance(source, dict) and source and "intent" not in arguments \
            and all(target.get(key) == value for key, value in source.items()):
        arguments = {key: value for key, value in arguments.items() if key != "source"}
        tool_note("source repeats target and belongs to another form of this call; ignored.")
    if "node_id" in target:
        node_id = target.pop("node_id")
        if "node_ref" not in target:
            target["node_ref"] = node_id
            tool_note("target.node_id is spelled node_ref; used as node_ref.")
        elif node_id != target["node_ref"]:
            target["node_id"] = node_id  # contradictory: leave it for validation to refuse
        else:
            tool_note("target.node_id duplicates node_ref; ignored.")
    arguments = _with_known_version(registry, arguments)
    arguments = _normalize_steps(arguments)
    try:
        definition = registry.require(str(arguments.get("operation_id")))
    except Exception:
        return {**arguments, "target": target}
    own = set(((definition.proposal_schema or {}).get("properties", {}).get("target") or {}).get("properties") or {})
    if definition.operation_id in _ARTIFACT_BOUND:
        own.add("artifact_id")
    unused = [field for field in _IDENTITY_FIELDS if field in target and field not in own]
    for field in unused:
        target.pop(field)
    if unused:
        tool_note(f"{definition.operation_id} does not use target.{', target.'.join(unused)}; ignored "
                  "(the backend binds node identity from run_id and node_ref).")
    return {**arguments, "target": target}


def _with_known_version(registry: "OperationRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    """An omitted operation_version is the operation's only version, when it has one."""
    from .tools import tool_note

    if arguments.get("operation_version") or not isinstance(arguments.get("operation_id"), str):
        return arguments
    versions = registry.versions(arguments["operation_id"])
    if len(versions) != 1:
        return arguments
    (version,) = versions
    tool_note(f"operation_version was omitted; {arguments['operation_id']} has one version, {version}.")
    return {**arguments, "operation_version": version}


_STEP_FIELDS = ("step_id", "operation_id", "depends_on")


def _step_fields_out_of_spec(step: dict[str, Any]) -> dict[str, Any]:
    """A step's own field written inside its spec, which the step lacks and the spec does not declare, moves out.

    Replay of 22ee4cf2: step_id written inside spec was refused twice as a step without step_id.
    """
    from .tools import tool_note
    from .workflow_contract_parts.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    spec = step["spec"]
    operation_id = step.get("operation_id") or spec.get("operation_id")
    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(str(operation_id))
    moved = [name for name in _STEP_FIELDS
             if name in spec and name not in step and (contract is None or name not in contract.allowed)]
    if not moved:
        return step
    tool_note(f"step {step.get('step_id') or spec.get('step_id') or operation_id}: {', '.join(moved)} "
              f"{'belongs' if len(moved) == 1 else 'belong'} to the step, not its spec; moved there.")
    return {**step, **{name: spec[name] for name in moved},
            "spec": {key: value for key, value in spec.items() if key not in moved}}


def _titles_as_effects(arguments: dict[str, Any], steps: list[Any]) -> tuple[dict[str, Any], list[Any]]:
    """A step's title, which a plan step has and a workflow step lacks, joins the effects the person reads.

    There it is the Agent's own description: it changes no step, and what it claims is checked like any effect.
    """
    from .tools import tool_note

    effects = arguments.get("expected_effect", [])
    titles = [step["title"].strip() for step in steps
              if isinstance(step, dict) and isinstance(step.get("title"), str) and step["title"].strip()]
    if not titles or not isinstance(effects, list):
        return arguments, steps
    tool_note("A step's title describes it; moved to expected_effect, where the person reads it.")
    kept = [{key: value for key, value in step.items() if key != "title"}
            if isinstance(step, dict) and isinstance(step.get("title"), str) and step["title"].strip() else step
            for step in steps]
    new = [title for title in dict.fromkeys(titles) if title not in effects]
    return {**arguments, "expected_effect": [*effects, *new]}, kept


def _normalize_steps(arguments: dict[str, Any]) -> dict[str, Any]:
    """Workflow steps written in an unambiguous variant of their contract, corrected with a note.

    Free-route round with Hy3 and Step-5 (2026-10-23): step-level model fields
    written inside every branch, and a concept the step's contract declares
    under another name. A near spelling or another library's name for a value
    is never guessed (2026-12-15 decision); validation refuses it naming what
    the step takes.
    """
    from ..contracts.common.errors import OperationValidationError
    from ..contracts.model.execution_profile import with_new_analysis_defaults
    from ..contracts.model.family import MODEL_FAMILY_SPEC_FIELDS
    from .tools import tool_note
    from .workflow_contract_parts.vocabulary import canonical_step_spec

    changes = arguments.get("changes")
    steps = changes.get("steps") if isinstance(changes, dict) else None
    if not isinstance(steps, list):
        return arguments
    arguments, steps = _titles_as_effects(arguments, steps)
    normalized = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("spec"), dict):
            normalized.append(step)
            continue
        step = _step_fields_out_of_spec(step)
        step = _family_step_as_genesis(step, index)
        _refuse_flat_genesis(step)
        if "source" in step and "source" not in step["spec"]:
            # The contract says source goes inside spec; written beside it, it can mean only that.
            step = {**{key: value for key, value in step.items() if key != "source"}, "spec": {**step["spec"], "source": step["source"]}}
            tool_note(f"step {step.get('step_id') or step.get('operation_id')}: source belongs inside spec; moved there.")
        spec, label = dict(step["spec"]), step.get("step_id") or step.get("operation_id")
        branches = spec.get("branches")
        if isinstance(branches, list) and branches and all(isinstance(item, dict) for item in branches):
            for field in sorted({"model_family", *MODEL_FAMILY_SPEC_FIELDS}):
                values = [branch.get(field) for branch in branches]
                if spec.get(field) is None and all(value is not None and value == values[0] for value in values):
                    spec[field] = values[0]
                    branches = [{key: value for key, value in branch.items() if key != field} for branch in branches]
                    tool_note(f"step {label}: {field} applies to the whole model.genesis step; moved out of its branches.")
            spec, branches = _lift_branch_model_options(spec, branches, label)
            spec = _covariance_named_by_options(spec, branches, label)
            spec, branches = _branch_fields_into_branches(spec, branches, label)
            spec["branches"] = branches
        if isinstance(spec.get("branches"), list):
            spec["branches"] = [dict(branch) if isinstance(branch, dict) else branch for branch in spec["branches"]]
        spec = _with_branch_ids(spec, label)
        for index, branch in enumerate(spec.get("branches") or ()):
            # An endogenous regressor is in the structural equation by definition, so listing it
            # as a predictor as well says the same thing twice (IV_INVALID_PARTITION, 5 refusals).
            endogenous = (branch.get("iv_endog") or spec.get("iv_endog")) if isinstance(branch, dict) else None
            if (isinstance(endogenous, list) and isinstance(branch.get("predictors"), list)
                    and set(map(str, endogenous)) & set(map(str, branch["predictors"]))):
                kept = [item for item in branch["predictors"] if str(item) not in set(map(str, endogenous))]
                spec["branches"][index] = {**branch, "predictors": kept}
                tool_note(f"step {label} branch {index}: an endogenous regressor enters through iv_endog; "
                          "removed it from predictors.")
        spec = _placed_by_contract(str(step.get("operation_id") or ""), spec, label)
        try:
            spec = canonical_step_spec(str(step.get("operation_id") or ""), spec, label)
        except OperationValidationError:
            pass
        normalized.append({**step, "spec": spec})
    normalized = with_new_analysis_defaults(normalized)
    return {**arguments, "changes": {**changes, "steps": _with_branch_column_bindings(_with_model_branch_dependencies(_with_implied_sources(normalized)))}}


def _family_step_as_genesis(step: dict[str, Any], index: int) -> dict[str, Any]:
    """A step naming a model family (model.ols) with a flat spec is the model.genesis step it declares.

    Compiled before permissions, references and validation read the step, so each of them sees
    model.genesis. Two v1.9.2 dev18-ask rounds: about 40 of 106 refused calls with a model.genesis step
    were refused for its nesting (a family field on the wrong level, another family's field, a branch
    without outcome or predictors).
    """
    from ..contracts.common.errors import OperationValidationError
    from ..research_orchestration import family_step, family_step_contract, family_steps
    from .tools import ToolVisibleError

    label = step.get("step_id") or step.get("operation_id")
    if step.get("operation_id") in family_steps():
        from .tools import _without_nulls, tool_note

        dropped: list[str] = []
        spec = _without_nulls([family_step_contract(step["operation_id"])["spec_schema"]], step["spec"], "", dropped)
        if dropped:
            tool_note(f"step {label}: {', '.join(dropped)} {'was' if len(dropped) == 1 else 'were'} null, which "
                      "this field never takes; read as not given. Leave out a field you do not set.")
            step = {**step, "spec": spec}
    try:
        compiled = family_step(step.get("operation_id"), step["spec"], label, path=f"changes.steps[{index}].spec")
    except OperationValidationError as exc:
        raise ToolVisibleError(str(exc)) from exc
    if compiled is None:
        return step
    operation_id, spec = compiled
    return {**step, "operation_id": operation_id, "spec": spec}


def requirement_operations(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bind all plan definitions to the steps, settings and versions that will run.

    A plan step naming model.ols is saved as model.genesis, and so is the workflow that carries it out. A
    definition left as model.ols matched neither, so a finished fit could never be checked against it. Compiled
    together, because a likelihood comparison in the same plan decides the covariance of the fits it reads.
    """
    from ..contracts.model.execution_profile import with_new_analysis_defaults

    return with_new_analysis_defaults(
        [_family_step_as_genesis(operation, index) for index, operation in enumerate(operations)])


def _refuse_flat_genesis(step: dict[str, Any]) -> None:
    """A model.genesis step written flat, with no branches, is refused with the family step it can be resent as.

    Live explore7 on 99e0f8691: cluster_rct sent model.genesis with model_family, outcome and predictors beside
    each other and was refused for unsupported fields; the family step form was never named.
    """
    import json

    from ..contracts.common.errors import OperationValidationError
    from ..research_orchestration import family_step, family_steps
    from ..research_specifications import FAMILY_STEP_TARGET
    from .tools import ToolVisibleError

    spec = step["spec"]
    family = spec.get("model_family")
    if step.get("operation_id") != FAMILY_STEP_TARGET or "branches" in spec or "outcome" not in spec:
        return
    if not isinstance(family, str) or f"model.{family}" not in family_steps():
        return
    label = step.get("step_id") or FAMILY_STEP_TARGET
    resent = {**step, "operation_id": f"model.{family}",
              "spec": {key: value for key, value in spec.items() if key != "model_family"}}
    try:
        family_step(resent["operation_id"], resent["spec"], label)
    except OperationValidationError as exc:
        problem = f" As a family step it is still refused: {exc}"
    else:
        problem = ""
    shown = json.dumps(resent, ensure_ascii=False, sort_keys=True, default=str)
    raise ToolVisibleError(
        f"workflow step {label}: {FAMILY_STEP_TARGET} takes branches. One model is a model.<family> step written "
        f"flat; nothing ran. Resend this step as {shown}" + (problem or "."))


def _branch_fields_into_branches(spec: dict[str, Any], branches: list[dict], label: Any) -> tuple[dict, list[dict]]:
    """A branch-only field written once on the step, which no branch gives, is every branch's.

    Live dev18 on c47f51679 and 375ebe71f: collinear and count_overdispersed named the outcome once on the step
    and were refused for an unsupported field.
    """
    from ..research_specifications import FROZEN_BRANCH_FIELDS, FROZEN_STEP_FIELDS
    from .tools import tool_note

    moved = []
    for field in sorted(FROZEN_BRANCH_FIELDS - FROZEN_STEP_FIELDS):
        if spec.get(field) is not None and all(field not in branch for branch in branches):
            value = spec[field]
            spec = {key: item for key, item in spec.items() if key != field}
            branches = [{**branch, field: deepcopy(value)} for branch in branches]
            moved.append(field)
    if moved:
        tool_note(f"step {label}: {', '.join(moved)} belong to each model branch; given once on the step, "
                  "copied into every branch.")
    return spec, branches


def _lift_branch_model_options(spec: dict[str, Any], branches: list[dict], label: Any) -> tuple[dict, list[dict]]:
    """Model options written alike inside every branch are the step's; a field among them that the
    family declares elsewhere goes where it declares it.

    Live dev18-ask on c47f51679: lmm_repeated and cluster_rct sent LMM options inside the branch and
    were told ten times that model_options lacked them.
    """
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS, MODEL_FAMILY_SPEC_FIELDS
    from ..research_specifications import FROZEN_BRANCH_FIELDS
    from .tools import tool_note

    options = [branch.get("model_options") for branch in branches]
    if spec.get("model_options") or not isinstance(options[0], dict) or not options[0] \
            or any(item != options[0] for item in options):
        return spec, branches
    family = MODEL_FAMILY_CONTRACTS.get(spec.get("model_family"))
    declared = set(family.model_options_fields) if family is not None else set()
    lifted, moved = {}, []
    branches = [{key: value for key, value in branch.items() if key != "model_options"} for branch in branches]
    for key, value in options[0].items():
        if key not in declared and key in FROZEN_BRANCH_FIELDS and all(key not in branch for branch in branches):
            branches = [{**branch, key: value} for branch in branches]
            moved.append(f"{key} to each branch")
        elif key not in declared and key in MODEL_FAMILY_SPEC_FIELDS and spec.get(key) is None:
            spec = {**spec, key: value}
            moved.append(f"{key} to the step")
        else:
            lifted[key] = value
    spec = {**spec, **({"model_options": lifted} if lifted else {})}
    tool_note(f"step {label}: model_options apply to the whole model.genesis step; moved out of its branches"
              + (" (" + ", ".join(moved) + ", where the family declares them)" if moved else "") + ".")
    return spec, branches


def _covariance_named_by_options(spec: dict[str, Any], branches: list[dict], label: Any) -> dict[str, Any]:
    """A cluster column in model_options, with no covariance anywhere, names clustered covariance.

    Replay of dev18 cluster_rct on 375ebe71f: model_options {"cluster": "classroom"} with no covariance had
    one valid reading. The family's declarations decide: it takes model_options.cluster exactly when it
    clusters, and it offers clustered covariance.
    """
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
    from .tools import tool_note

    family = MODEL_FAMILY_CONTRACTS.get(spec.get("model_family"))
    options = spec.get("model_options") if isinstance(spec.get("model_options"), dict) else {}
    if (family is None or "cluster" not in family.model_options_fields
            or "clustered" not in family.genesis_covariances or not options.get("cluster")
            or spec.get("covariance") is not None or any(branch.get("covariance") is not None for branch in branches)):
        return spec
    tool_note(f"step {label}: model_options.cluster {options['cluster']} clusters the standard errors; "
              "covariance set to clustered.")
    return {**spec, "covariance": "clustered"}


def _with_branch_column_bindings(steps: list[Any]) -> list[Any]:
    """A column-bound step that names a model branch reads that branch's outcome and predictors.

    Live dev18 rounds on c47f51679 and 375ebe71f: influence and Breusch-Pagan steps sent branch_id, which they
    do not take, beside the model step that fits it. The declared column_bindings decide: one string role takes
    the outcome, one array role the predictors. A branch with categorical or polynomial terms, bindings that
    disagree with the branch, or a branch no single model step fits are left for validation.
    """
    from .tools import tool_note
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    def contract(step):
        return WORKFLOW_STEP_SPEC_CONTRACTS.get(step.get("operation_id")) if isinstance(step, dict) else None

    fits = {}
    for step in steps:
        if contract(step) is not None and contract(step).produces_model_branches:
            for branch in (step.get("spec") or {}).get("branches") or ():
                if isinstance(branch, dict) and branch.get("branch_id"):
                    fits.setdefault(branch["branch_id"], []).append((step, branch))
    bound = []
    for step in steps:
        spec = step.get("spec") if isinstance(step, dict) else None
        declared = contract(step)
        schema = ((declared.field_schemas or {}).get("column_bindings") or {}) if declared is not None else {}
        roles = schema.get("properties") or {}
        if not isinstance(spec, dict) or "branch_id" not in spec or "branch_id" in declared.allowed or not roles:
            bound.append(step)
            continue
        named = fits.get(spec["branch_id"], [])
        single = [role for role, kind in roles.items() if kind.get("type") == "string"]
        many = [role for role, kind in roles.items() if kind.get("type") == "array"]
        if len(named) != 1 or len(single) > 1 or len(many) > 1:
            bound.append(step)
            continue
        producer, branch = named[0]
        if branch.get("categorical") or branch.get("polynomials") or not isinstance(branch.get("predictors"), list):
            bound.append(step)
            continue
        columns = {**({single[0]: branch.get("outcome")} if single else {}),
                   **({many[0]: list(branch["predictors"])} if many else {})}
        given = spec.get("column_bindings") if isinstance(spec.get("column_bindings"), dict) else {}
        if any(role in given and given[role] != value for role, value in columns.items()):
            bound.append(step)
            continue
        spec = {key: value for key, value in spec.items() if key != "branch_id"}
        spec["column_bindings"] = {**columns, **given}
        if "source" not in spec and isinstance((producer.get("spec") or {}).get("source"), dict):
            spec["source"] = producer["spec"]["source"]
        depends_on = list(step.get("depends_on") or [])
        if producer["step_id"] not in depends_on:
            depends_on.append(producer["step_id"])
        tool_note(f"step {step['step_id']}: {step['operation_id']} takes columns, not branch_id; it reads branch "
                  f"{branch['branch_id']} of {producer['step_id']} as column_bindings "
                  + json.dumps(spec["column_bindings"], ensure_ascii=False) + ".")
        bound.append({**step, "spec": spec, "depends_on": depends_on})
    return bound


def _with_model_branch_dependencies(steps: list[Any]) -> list[Any]:
    """A step that reads a model branch of this workflow depends on the one model step that can supply it.

    Live dev18-ask on 375ebe71f: four white tests named a branch without the model step that fits it.
    """
    from .tools import tool_note
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    def contract(step):
        return WORKFLOW_STEP_SPEC_CONTRACTS.get(step.get("operation_id")) if isinstance(step, dict) else None

    producers = {step["step_id"]: [branch.get("branch_id") for branch in (step.get("spec") or {}).get("branches") or ()
                                   if isinstance(branch, dict)]
                 for step in steps if contract(step) is not None and contract(step).produces_model_branches
                 and isinstance(step.get("step_id"), str)}
    bound = []
    for step in steps:
        spec = step.get("spec") if isinstance(step, dict) else None
        if contract(step) is None or contract(step).reference_resolver_key != "workflow.model_branch" \
                or not isinstance(spec, dict):
            bound.append(step)
            continue
        depends_on = list(step.get("depends_on") or [])
        branch_id = spec.get("branch_id")
        direct = [item for item in depends_on if item in producers]
        if branch_id in (None, ""):
            pool = direct or list(producers)
            fits = [(item, branch) for item in pool for branch in producers[item]]
            if len(fits) == 1:
                spec = {**spec, "branch_id": fits[0][1]}
                depends_on = depends_on if fits[0][0] in depends_on else [*depends_on, fits[0][0]]
                tool_note(f"step {step['step_id']}: reads branch {fits[0][1]} of {fits[0][0]}, the one model branch "
                          "it can mean.")
        elif not any(branch_id in producers[item] for item in direct):
            declaring = [item for item, branches in producers.items() if branch_id in branches]
            if len(declaring) == 1:
                depends_on = [*depends_on, declaring[0]]
                tool_note(f"step {step['step_id']}: branch {branch_id} is fitted by {declaring[0]}; added it to "
                          "depends_on.")
        bound.append({**step, "spec": spec, "depends_on": depends_on})
    return bound


def _with_implied_sources(steps: list[Any]) -> list[Any]:
    """A step that reads a frame takes the one upstream dataset it can only mean as its source.

    W0 and v1.9.1 dev18-ask: ten refusals told the Agent to add the very source the refusal named.
    """
    from .tools import tool_note
    from .workflow_contract_parts.graph import implied_sources

    implied = implied_sources(steps)
    for step_id, producer in sorted(implied.items()):
        tool_note(f"step {step_id}: reads the dataset produced by {producer}, its only upstream dataset; "
                  "bound as spec.source.")
    return [{**step, "spec": {**step["spec"], "source": {"from_step": implied[step["step_id"]],
                                                         "output": "produced_dataset"}}}
            if isinstance(step, dict) and step.get("step_id") in implied else step for step in steps]


def _with_branch_ids(spec: dict[str, Any], label: Any) -> dict[str, Any]:
    """A model branch written without branch_id is named after its step: ``<step>`` alone, ``<step>_<n>`` among several.

    W0 dev18-ask on 90fcbe68: four tasks lost a request to "each model branch requires a branch_id".
    """
    from .tools import tool_note

    branches = spec.get("branches")
    if not isinstance(label, str) or not isinstance(branches, list) or not all(isinstance(b, dict) for b in branches):
        return spec
    missing = [index for index, branch in enumerate(branches) if branch.get("branch_id") in (None, "")]
    if not missing:
        return spec
    taken = {str(branch["branch_id"]) for branch in branches if branch.get("branch_id") not in (None, "")}
    named = [dict(branch) for branch in branches]
    for index in missing:
        candidate = label if len(branches) == 1 else f"{label}_{index + 1}"
        if candidate in taken:
            return spec
        named[index]["branch_id"] = candidate
        taken.add(candidate)
    tool_note(f"step {label}: a model branch without branch_id is named "
              + ", ".join(named[index]["branch_id"] for index in missing) + ".")
    return {**spec, "branches": named}


_COLUMN_ROLE_SUFFIXES = ("_column", "_col", "_variable", "_var")


def _declared_name(given: str, declared: Mapping[str, Any]) -> str | None:
    """The one declared name ``given`` can mean, or None when it means none or several.

    Only spellings of one name: alpha is never read as 1 - confidence_level, because alpha also
    names a penalty (prediction.native_ridge) and a smoothing weight (time_series.ets_trend).
    """

    if given in declared:
        return given
    stem = next((given[:-len(suffix)] for suffix in _COLUMN_ROLE_SUFFIXES if given.endswith(suffix)), given)
    spellings = {stem, *(stem + suffix for suffix in _COLUMN_ROLE_SUFFIXES)} - {given}
    names = [name for name in declared if name in spellings]
    return names[0] if len(names) == 1 else None


def _placed_by_contract(operation_id: str, spec: dict[str, Any], label: Any) -> dict[str, Any]:
    """A step written with its contract's fields at the wrong level, under another spelling of one
    declared name, or without fields that have one possible value, read as the contract declares it.

    2,119 live runs: a column role or option at the top of spec (survival.kaplan_meier duration, event,
    group, confidence_level), duration_column for duration, and options or input_mode omitted although
    nothing in them was required (test.chi_square, the diagnostics) were refused. The declared
    field_schemas decide: a name that fits no declared field, or more than one, is left for validation.
    """
    from .tools import tool_note
    from ..contracts.workflow.contracts import with_field_defaults
    from .workflow_contract_parts.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    if contract is None:
        return spec
    nested = {name: schema["properties"] for name, schema in (contract.field_schemas or {}).items()
              if isinstance(schema, Mapping) and schema.get("type") == "object"
              and isinstance(schema.get("properties"), Mapping) and schema.get("additionalProperties") is False}
    spec = {key: dict(value) if key in nested and isinstance(value, dict) else value for key, value in spec.items()}
    for key in [key for key in spec if key not in contract.allowed and key not in {"source", "source_artifact_fingerprint"}]:
        fits = [(holder, name) for holder, declared in nested.items()
                if (name := _declared_name(key, declared)) is not None]
        if len(fits) != 1:
            continue
        holder, name = fits[0]
        target = spec.setdefault(holder, {})
        if not isinstance(target, dict) or name in target:
            continue
        target[name] = spec.pop(key)
        tool_note(f"step {label}: {key} is {holder}.{name} in {operation_id}; moved there.")
    for holder, declared in nested.items():
        target = spec.get(holder)
        if not isinstance(target, dict):
            continue
        for key in [key for key in target if key not in declared]:
            name = _declared_name(key, declared)
            if name is None or name in target:
                continue
            target[name] = target.pop(key)
            tool_note(f"step {label}: {holder}.{key} is {holder}.{name} in {operation_id}; used as that.")
    def report(name, value):
        tool_note(f"step {label}: {name} has one value in {operation_id}, {value}; filled in.")

    return with_field_defaults(contract, spec, fill_null_choices=True, report_choice=report)


def _accept_backend_bound_identity(schema: dict[str, Any], operation_id: str) -> None:
    """Agent-facing target: references required, backend-bound identity optional and unused."""
    target = schema.get("properties", {}).get("target")
    if not isinstance(target, dict) or "properties" not in target:
        return
    bound = [*_BOUND_IDENTITY, *(["artifact_id"] if operation_id in _ARTIFACT_BOUND else [])]
    target["required"] = [field for field in target.get("required", []) if field not in bound]
    for field in bound:
        target["properties"].setdefault(field, {"type": "string", "maxLength": 500})
    note = ("The backend binds " + ", ".join(bound) + " from run_id and node_ref; values given here are not used.")
    target["description"] = (target.get("description", "") + " " + note).strip()


def _accept_server_known_fields(schema: dict[str, Any], operation_id: str) -> None:
    """Review notes are optional for the Agent, and so is the node context wherever the backend binds it."""
    optional = {"evidence_refs", "expected_effect", "risks"}
    if operation_id in SERVER_BOUND_CONTEXT:
        optional.add("preconditions")
        preconditions = schema["properties"]["preconditions"]
        preconditions["required"] = []
        preconditions["description"] = (
            "Omit. The backend binds the node context from target, and the head from the view this request "
            "was sent with; a head that moved since your last node read is refused as a stale view.")
    if operation_id == "operation.multi_step":
        optional.add("target")
        schema["properties"]["target"]["description"] = (
            schema["properties"]["target"].get("description", "")
            + " Omit to use the plan's analysis source.").strip()
    schema["required"] = [field for field in schema.get("required", []) if field not in optional]


def _request_branch(definition):
    """Keep selectors and server bindings on the input boundary, outside durable proposals."""
    name = definition.operation_id
    schema = deepcopy(definition.proposal_schema)
    properties = schema["properties"]
    properties["operation_id"] = {"type": "string", "const": name}
    if name == "model.rerun":
        properties["target"]["properties"]["result_id"] = {
            "type": "string", "minLength": 1, "maxLength": 500,
            "description": "Clustered OLS only. Preserve the requested result ID. Required without a source primary.",
        }
        for patch in properties["changes"]["oneOf"]:
            if set(patch.get("properties", {})) == {"covariance", "entity_col"}:
                patch["description"] = (
                    "Eligible OLS only (covariance unadjusted or hc3). Supply covariance=clustered and entity_col naming "
                    "the cluster column. The server binds preconditions.analysis_loop before approval."
                )
    elif name == "graph.fork":
        target = properties["target"]
        target["required"] = [field for field in target.get("required", []) if field != "source_session_entry_id"]
        target["description"] = "The backend binds source_session_entry_id to the current Chain leaf."
    elif name == "data.columns.cast":
        properties["target"]["description"] = (
            "Supply run_id, node_ref and casts. The backend binds artifact_id "
            "from the data node and computes the preview fingerprint."
        )
    _accept_backend_bound_identity(schema, name)
    _accept_server_known_fields(schema, name)
    return schema


class OperationRegistry(WorkbenchOperationRegistry):
    """Project one registered operation set for the conversation interface."""

    def boundary(self) -> dict[str, list[dict[str, str]]]:
        """Return registry-owned non-mutating and unavailable boundaries."""

        return {
            "advisory": [
                {
                    "id": "analysis.explain",
                    "label": "Compare results and explain diagnostics",
                    "description": "Ask for evidence-based explanations without directly changing the graph or running data.",
                },
                {
                    "id": "analysis.suggest",
                    "label": "Suggest the next analysis step",
                    "description": "Get recommendations without automatically executing a multi-step plan.",
                },
                {
                    "id": "operation.multi_step",
                    "label": "Run a multi-step statistical workflow",
                    "description": (
                        "Compile the selected data into typed steps under one "
                        "confirmation; the Agent cannot change statistical semantics."
                    ),
                },
            ],
            "unsupported": [
                {
                    "id": "data.cleaning",
                    "label": "Modify data-cleaning rules",
                    "description": "No corresponding typed operation is available yet.",
                },
                {
                    "id": "workspace.arbitrary",
                    "label": "Arbitrary file, code, or network operations",
                    "description": "The Agent has no arbitrary shell, file, Python, or network tools.",
                },
            ],
        }

    def chain_tool_operation_ids(self) -> list[str]:
        return sorted({name for name, info in self.language_operations(("chain",))
                       if "active_head" in info.scope_requirements or name in EXPORTS})

    def proposal_tool_schema(self, *, only: str | None = None) -> dict[str, Any]:
        """Project the Tool union, or just the operation pinned by a server-owned request."""
        allowed = self.natural_language_operation_ids(scope_requirements=("chain", "active_head"))
        base = proposal_schema(
            operation={"type": "string", "enum": allowed}, version={"type": "string"},
            target={"type": "object"}, preconditions={"type": "object"}, changes={"type": "object"},
        )
        schemas = []
        for key, info in sorted(self.declarations()):
            if not info.natural_language_enabled or (only is not None and key[0] != only):
                continue
            definition = self._definitions[key]
            if definition.proposal_schema:
                schemas.append(_request_branch(definition))
        base["oneOf"] = schemas or [False]
        base["required"] = [field for field in base.get("required", [])
                            if all(field in schema.get("required", []) for schema in schemas)]
        base["description"] = "A typed, confirmation-gated Workbench operation proposal."
        return base
