"""Validate workflow source bindings, visible columns, and dependency order."""
from __future__ import annotations

import difflib
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from ...contracts.common.errors import OperationValidationError
from ...refusals import refuse
from ...research_contracts import current_compilation, same_request, structure_key, workflow_compilation
from ...research_specifications import percentile_producer
from ...services.family_evidence import head
from ...services.workflow_capability_registry import validation_only_reason
from ...native_research import NATIVE_RESEARCH_OPERATIONS
from .contracts import SUPPORTED_STEP_OUTPUTS, _STEP_ID_PATTERN, with_field_defaults
from . import registry
from .registry import WORKFLOW_STEP_SPEC_CONTRACTS
from .validation import _validate_step_spec
from .vocabulary import canonical_step_spec

def _spec_columns(operation_id: str, spec: Mapping[str, Any]) -> set[str]:
    if operation_id not in WORKFLOW_STEP_SPEC_CONTRACTS:
        return set()
    return WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation_id).bind(spec)[0]


def _data_output_columns(
    operation_id: str, spec: Mapping[str, Any], visible: set[str]
) -> set[str] | None:
    """Project a data-operation output shape for downstream compile checks.

    None means the columns depend on the data: long-to-wide makes one per value.
    Execution still checks each reference against the real output.
    """

    operation = operation_id.removeprefix("data.")
    if operation == "reshape" and spec.get("direction") == "long_to_wide":
        return None
    from ...data_operation_registry import get_data_operation

    declared = get_data_operation(operation)
    if declared is not None:
        return declared.output_columns(spec, set(visible))
    if operation == "feature_recipe":
        return {*visible, str(spec.get("output"))}
    return set(visible)


_SHAPE_PROBLEMS = (" is not a field here", " is required", " must be one of", "unsupported field", " must be a ")


def _with_step_fields(operation_id: str, error: OperationValidationError) -> OperationValidationError:
    """Append published fields to shape errors only."""

    from .signature import published_step_signature

    text = str(error)
    if not any(marker in text for marker in _SHAPE_PROBLEMS):
        return error
    signature = published_step_signature(operation_id)
    return OperationValidationError(f"{text}. Fields of {operation_id}: {signature}.") if signature else error


def _required_terminals(step, by_id, ancestors) -> list[str]:
    """The complete input must cover every producer. Keep replay-only chains on their legacy path."""

    if step["operation_id"] not in registry.STEP_CONSUMES_INPUT_FRAME or "source" in step["spec"]:
        return []
    producers = {key for key in ancestors[step["step_id"]]
                 if by_id[key]["operation_id"] in registry.STEP_PRODUCES_DATASET}
    if not producers or (step["operation_id"] not in NATIVE_RESEARCH_OPERATIONS and all(
            by_id[key]["operation_id"] in registry.STEP_REPLAYABLE_BY_RECIPE for key in producers)):
        return []
    last = max(producers, key=lambda key: len(ancestors[key]))
    if producers - {last} <= ancestors[last]:
        return [last]
    return sorted(key for key in producers if not any(key in ancestors[other] for other in producers))


def _can_inherit_input(step, producer):
    """Order-only dependencies cannot imply a projection that removes a required column."""
    declaration = WORKFLOW_STEP_SPEC_CONTRACTS.get(step["operation_id"])
    if (producer["step_id"] in step.get("depends_on", ()) or declaration is None
            or not all(key in step["spec"] for key in declaration.required)):
        return True
    try:
        required = _spec_columns(step["operation_id"], step["spec"])
        possible = _data_output_columns(producer["operation_id"], producer["spec"], required)
    except (KeyError, ValueError, TypeError, AttributeError, OperationValidationError):
        return False
    return possible is None or required <= possible


def implied_sources(steps: list[Any]) -> dict[str, str]:
    """Project unambiguous sources onto request arguments. Leave invalid graphs to the compiler."""

    by_id: dict[str, dict[str, Any]] = {}
    for step in steps:
        if (not isinstance(step, Mapping) or not isinstance(step.get("step_id"), str)
                or not isinstance(step.get("operation_id"), str) or not isinstance(step.get("spec"), Mapping)
                or step["step_id"] in by_id):
            return {}
        dependencies = step.get("depends_on", [])
        if not isinstance(dependencies, list) or not all(isinstance(dep, str) for dep in dependencies):
            return {}
        if "source" in step or "source" in step["spec"]:
            source = step["spec"].get("source", step.get("source"))
            if not isinstance(source, Mapping) or not isinstance(source.get("from_step"), str):
                return {}
            if source["from_step"] not in dependencies:
                dependencies = [*dependencies, source["from_step"]]
        by_id[step["step_id"]] = {**step, "depends_on": dependencies}
    if any(dep not in by_id for step in by_id.values() for dep in step["depends_on"]):
        return {}
    try:
        ancestors = _step_ancestors(_topological_order(list(by_id.values())))
    except OperationValidationError:
        return {}
    return {key: terminals[0] for key, step in by_id.items()
            if "source" not in step and len(terminals := _required_terminals(step, by_id, ancestors)) == 1
            and _can_inherit_input(step, by_id[terminals[0]])}


def _with_step_level_source(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    """Move a step's source into its spec, rejecting conflicting declarations."""

    if "source" not in entry or not isinstance(entry.get("spec"), Mapping):
        return entry
    spec = entry["spec"]
    if "source" in spec and spec["source"] != entry["source"]:
        raise OperationValidationError(
            f"workflow step {entry.get('step_id')} has one source beside spec and a different one inside it; "
            "a step reads one source, inside spec"
        )
    moved = {key: value for key, value in entry.items() if key != "source"}
    moved["spec"] = {**spec, "source": entry["source"]}
    return moved


REPORT_OUTSIDE_WORKFLOW = "Report required_steps must identify earlier workflow steps of this changes.steps"


@dataclass
class _CheckedGraph:
    ordered: list[dict[str, Any]]
    ancestors: dict[str, frozenset[str]]
    schemas: set[frozenset[str]] = field(default_factory=set)


def _graph_key(steps):
    return structure_key(steps, WORKFLOW_STEP_SPEC_CONTRACTS.revision)


def validate_workflow_steps(
    steps: Any,
    *,
    available_columns: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Validate an Agent-composed plan: identity, DAG, specs, and schema."""

    compilation = current_compilation()
    graphs = compilation.graphs if compilation is not None else None
    key = _graph_key(steps) if graphs is not None else None
    checked = graphs.get(key) if key is not None else None
    schema = None if available_columns is None else frozenset(str(column) for column in available_columns)
    if checked is None:
        checked = _validate_structure(steps, schema)
        if key is not None and (canonical := _graph_key(checked.ordered)) is not None and key[0] == canonical[0]:
            checked.ordered = deepcopy(checked.ordered)
            graphs[key] = graphs[canonical] = checked
    elif schema is not None and schema not in checked.schemas:
        _validate_columns(checked.ordered, checked.ancestors, schema)
        checked.schemas.add(schema)
    return deepcopy(checked.ordered) if key is not None else checked.ordered


def same_step_spec(declared, executed):
    """Match approved settings, including JSON types, without rewriting either receipt."""
    operation = declared["operation_id"]
    if declared["step_id"] != executed["step_id"] or operation != executed["operation_id"]:
        return False
    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation)
    return same_request(with_field_defaults(contract, declared["spec"]), with_field_defaults(contract, executed["spec"]))


def declared_outcomes(spec):
    """The outcome columns a step names, wherever its operation declares them."""
    holders = (spec, spec.get("column_bindings"), *(spec.get("branches") or ()))
    return {str(holder["outcome"]) for holder in holders if isinstance(holder, Mapping) and holder.get("outcome")}


def validate_declared_spec(step_id, operation_id, spec, *, index=None):
    """Check a typed declaration or a workflow entry with its original field location."""
    declares_source = "source" in spec
    source_commitment = spec.get("source")
    operation_spec = {key: value for key, value in spec.items() if key != "source"}
    if declares_source:
        _validate_source_commitment(step_id, source_commitment)
        if operation_id in WORKFLOW_STEP_SPEC_CONTRACTS and operation_id not in registry.STEP_CONSUMES_INPUT_FRAME:
            raise OperationValidationError(
                f"workflow step {step_id} operation {operation_id} does not read "
                "a workflow input frame, so it cannot declare a source. Operations "
                "that can: " + ", ".join(sorted(registry.STEP_CONSUMES_INPUT_FRAME))
            )
    if operation_id not in WORKFLOW_STEP_SPEC_CONTRACTS:
        return dict(spec)
    if index is not None:
        operation_spec = canonical_step_spec(operation_id, operation_spec, step_id)
    try:
        operation_spec = _validate_step_spec(operation_id, operation_spec)
    except OperationValidationError as exc:
        from ...refusals import refusal_fix

        error = _with_step_fields(operation_id, exc)
        fix = refusal_fix(exc)
        if index is not None and fix.get("choices") and fix.get("field"):
            error.refusal_fix = {**fix, "field": f"changes.steps[{index}].spec.{fix['field']}"}
        if error is exc:
            raise
        raise error from exc
    if declares_source:
        operation_spec["source"] = dict(source_commitment)
    return operation_spec


def _validate_structure(steps, schema):
    if not isinstance(steps, list) or not steps:
        raise OperationValidationError("workflow steps must be a non-empty list")
    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(steps):
        if not isinstance(entry, Mapping):
            raise OperationValidationError("each workflow step must be an object")
        entry = _with_step_level_source(entry)
        unknown = set(entry) - {"step_id", "operation_id", "spec", "depends_on", "expected_artifacts"}
        if unknown:
            raise OperationValidationError(
                "workflow step contains unknown field(s): " + ", ".join(sorted(unknown))
            )
        step_id = entry.get("step_id")
        if not isinstance(step_id, str) or _STEP_ID_PATTERN.fullmatch(step_id) is None:
            raise OperationValidationError(f"invalid workflow step_id: {step_id!r}")
        if step_id in seen_ids:
            raise OperationValidationError(f"duplicate workflow step_id: {step_id}")
        seen_ids.add(step_id)
        operation_id = entry.get("operation_id")
        if not isinstance(operation_id, str) or operation_id not in WORKFLOW_STEP_SPEC_CONTRACTS:
            raise OperationValidationError(
                f"workflow step {step_id} operation_id is unsupported: {operation_id!r}"
            )
        if reason := validation_only_reason(operation_id, WORKFLOW_STEP_SPEC_CONTRACTS[operation_id]):
            raise refuse(OperationValidationError, reason, field="operation_id",
                         decide="Choose a registered method with its own execution route.")
        spec = entry.get("spec")
        if not isinstance(spec, Mapping):
            raise OperationValidationError(f"workflow step {step_id} spec must be an object")
        depends_on = entry.get("depends_on", [])
        if not isinstance(depends_on, list) or any(
            not isinstance(item, str) or not item for item in depends_on
        ):
            raise OperationValidationError(f"workflow step {step_id} depends_on must be step ids")
        normalized_spec = validate_declared_spec(step_id, operation_id, spec, index=index)
        normalized.append(
            {
                "step_id": step_id,
                "operation_id": str(operation_id),
                "spec": normalized_spec,
                "depends_on": list(dict.fromkeys(depends_on)),
                "expected_artifacts": [
                    str(item) for item in entry.get("expected_artifacts", []) or []
                ],
            }
        )

    by_id = {step["step_id"]: step for step in normalized}
    from ...postestimation.workflow_steps import bind_model_step_dependencies

    for step in normalized:
        bind_model_step_dependencies(step, by_id, WORKFLOW_STEP_SPEC_CONTRACTS)
    for step in normalized:
        if "source" not in step["spec"]:
            continue
        source = step["spec"]["source"]
        from_step = source["from_step"]
        if from_step == step["step_id"]:
            raise OperationValidationError(
                f"workflow step {step['step_id']} source refers to itself"
            )
        producer = by_id.get(from_step)
        if producer is None:
            raise OperationValidationError(
                f"workflow step {step['step_id']} source refers to unknown step: {from_step} "
                "(use a dataset producer in this workflow or omit spec.source only to read the target table)."
            )
        if producer["operation_id"] not in registry.STEP_PRODUCES_DATASET:
            raise OperationValidationError(
                f"workflow step {step['step_id']} source refers to {from_step}, which "
                f"does not produce a dataset: {producer['operation_id']}. Steps that "
                "produce a dataset: " + ", ".join(sorted(registry.STEP_PRODUCES_DATASET))
            )
        if from_step not in step["depends_on"]:
            step["depends_on"] = [*step["depends_on"], from_step]

    known = by_id.keys()
    for step in normalized:
        missing = [dep for dep in step["depends_on"] if dep not in known]
        if missing:
            missing_ids = ", ".join(dep[:48] + ("…" if len(dep) > 48 else "") for dep in missing[:3])
            if len(missing) > 3:
                missing_ids += f", … ({len(missing) - 3} more)"
            current, more_current = head(sorted(known), 6)
            current_ids = ", ".join(current)
            if more_current:
                current_ids += f", … ({more_current} more)"
            raise OperationValidationError(
                f"workflow step {step['step_id']} depends on unknown step(s): {missing_ids}. "
                "depends_on names only step IDs in this changes.steps; "
                f"current step_ids: {current_ids}. "
                "For an earlier operation's results, inspect_completed_operations at its recorded scope and "
                "use emitted registered artifact refs where the consumer supports them; "
                "do not add or rerun old steps just to satisfy a dependency reference."
            )
        if step["step_id"] in step["depends_on"]:
            raise OperationValidationError(f"workflow step {step['step_id']} depends on itself")

    ordered = _topological_order(normalized)
    ancestors = _step_ancestors(ordered)
    _reject_unreadable_data_sources(ordered, by_id, ancestors)
    if schema is not None:
        _validate_columns(ordered, ancestors, schema)
    _validate_references(ordered, by_id)
    return _CheckedGraph(ordered, ancestors, {schema} if schema is not None else set())


def _validate_references(ordered, by_id):
    prior_ids = set()
    for step in ordered:
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]]
        if contract.percentile_inputs:
            percentile_producer(by_id, (by_id[key] for key in step["depends_on"]), contract, step["spec"],
                                contracts=WORKFLOW_STEP_SPEC_CONTRACTS)
        if contract.reference_resolver_key == "workflow.step_artifacts":
            required = set(step["spec"].get("required_steps", ()))
            if not required.issubset(prior_ids):
                outside = ", ".join(sorted(required - prior_ids))
                raise OperationValidationError(
                    f"{REPORT_OUTSIDE_WORKFLOW}; not here: "
                    f"{outside}. A report covers the steps of the workflow that carries it; for results of earlier "
                    "requests propose the compose_report step that inspect_analysis_completion returns.")
        prior_ids.add(step["step_id"])
        if contract.reference_resolver_key != "workflow.model_branch":
            continue
        matches = [
            (producer["spec"], branch)
            for producer in (by_id[key] for key in step["depends_on"])
            if WORKFLOW_STEP_SPEC_CONTRACTS[producer["operation_id"]].produces_model_branches
            for branch in producer["spec"]["branches"]
            if branch["branch_id"] == step["spec"]["branch_id"]
        ]
        if len(matches) != 1:
            _refuse_unbound_branch(step, matches, ordered, contract, list(by_id).index(step["step_id"]))
        from ...postestimation.workflow_steps import check_producer_branch

        check_producer_branch(contract, step["spec"], *matches[0])


def _validate_columns(ordered, ancestors, available):
    by_id = {step["step_id"]: step for step in ordered}
    output_columns: dict[str, set[str] | None] = {}
    for step in ordered:
        source = step["spec"].get("source")
        if isinstance(source, Mapping):
            upstream = output_columns[source["from_step"]]
            if upstream is None:
                output_columns[step["step_id"]] = None
                continue
            input_visible = set(upstream)
        else:
            input_visible = set(available)
            for ancestor_id in ancestors[step["step_id"]]:
                ancestor = by_id[ancestor_id]
                if ancestor["operation_id"] in {
                    "statistical.derive_numeric",
                    "statistical.derive_boolean",
                }:
                    input_visible.update(output_columns[ancestor_id] or ())
        referenced = _spec_columns(step["operation_id"], step["spec"])
        missing = sorted(referenced - input_visible)
        if missing:
            derived_elsewhere = sorted(
                other["step_id"] for other in ordered
                if other["operation_id"] in {"statistical.derive_numeric", "statistical.derive_boolean"}
                and {str(recipe["output_name"]) for recipe in other["spec"]["recipes"]} & set(missing)
            )
            hint = (f" Add {', '.join(derived_elsewhere)} to this step's depends_on: it creates them."
                    if derived_elsewhere else "")
            if not derived_elsewhere and "column_bindings" in step["spec"]:
                hint += (" Bind only columns of the table: a model term (the intercept, an interaction, a "
                         "generated regressor) is not one. options.intercept adds the intercept; any other "
                         "term must first be made a column, for example with data.feature_recipe.")
            raise OperationValidationError(
                f"workflow step {step['step_id']} references missing column(s): "
                + ", ".join(missing)
                + ". Columns it can read: "
                + _readable_columns(missing, input_visible)
                + _case_hint(missing, input_visible)
                + _near_hint(missing, input_visible)
                + hint
            )
        result_visible = set(input_visible)
        if step["operation_id"] == "prediction.native_forest_apply":
            from ...native_prediction_apply import CLASSIFICATION_OPERATION, apply_output_columns
            from ...native_research import native_result_operation

            options = step["spec"]["options"]
            columns = apply_output_columns(options, classification=(
                native_result_operation(options["model_artifact_id"]) == CLASSIFICATION_OPERATION))
            if input_visible.intersection(columns):
                raise OperationValidationError("FOREST_APPLY_INVALID_OUTPUT: choose new output column names")
            result_visible.update(columns)
        if step["operation_id"] in {"statistical.derive_boolean", "statistical.derive_numeric"}:
            outputs = {recipe["output_name"] for recipe in step["spec"]["recipes"]}
            if collisions := sorted(outputs & input_visible):
                raise OperationValidationError(
                    f"{step['operation_id']} output column already exists: " + ", ".join(collisions)
                )
            result_visible.update(outputs)
        if step["operation_id"].startswith("data."):
            result_visible = _data_output_columns(
                step["operation_id"], step["spec"], input_visible
            )
        output_columns[step["step_id"]] = result_visible


def _branch_producers(steps: list[dict[str, Any]], branch_id: Any) -> list[str]:
    return [producer["step_id"] for producer in steps
            if WORKFLOW_STEP_SPEC_CONTRACTS[producer["operation_id"]].produces_model_branches
            and any(branch["branch_id"] == branch_id for branch in producer["spec"]["branches"])]


def _refuse_unbound_branch(step, matches, ordered, contract, index) -> None:
    named = f"workflow step {step['step_id']} needs exactly one direct model dependency declaring its branch_id"
    alternative = (f" For a model fitted by an earlier operation, use {contract.completed_fit_alternative}."
                   if contract.completed_fit_alternative and not matches else "")
    if matches:
        declaring = _branch_producers([entry for entry in ordered if entry["step_id"] in step["depends_on"]],
                                      step["spec"]["branch_id"])
        raise refuse(OperationValidationError,
                     f"{named}; {len(declaring)} of its dependencies declare branch {step['spec']['branch_id']}. "
                     "Keep one of choices in depends_on.",
                     field=f"changes.steps[{index}].depends_on", choices=declaring)
    branches = [branch["branch_id"] for producer in ordered
                if WORKFLOW_STEP_SPEC_CONTRACTS[producer["operation_id"]].produces_model_branches
                for branch in producer["spec"]["branches"]]
    if not branches:
        raise OperationValidationError(f"{named}. This workflow has no model step.{alternative}")
    raise refuse(OperationValidationError,
                 f"{named}: no model step of this workflow declares branch {step['spec'].get('branch_id')!r}. "
                 f"Choose spec.branch_id from choices, the branches this workflow fits.{alternative}",
                 field=f"changes.steps[{index}].spec.branch_id", choices=branches)


READABLE_COLUMNS_SHOWN = 60


def _readable_columns(missing: list[str], visible: set[str]) -> str:
    """Show the closest readable columns and indicate any truncation."""
    if len(visible) <= READABLE_COLUMNS_SHOWN:
        return ", ".join(sorted(visible)) + "."

    def closeness(column: str) -> float:
        return max(difflib.SequenceMatcher(None, column.lower(), name.lower()).ratio() for name in missing)

    shown, more = head(sorted(sorted(visible), key=closeness, reverse=True), READABLE_COLUMNS_SHOWN)
    return (", ".join(shown) + f"; {more} more not shown (inspect_data_schema lists "
            "every column).")


def _case_hint(missing: list[str], visible: set[str]) -> str:
    """Report a unique case-insensitive match."""

    by_lower: dict[str, list[str]] = {}
    for column in visible:
        by_lower.setdefault(column.lower(), []).append(column)
    pairs = [f"{name} -> {by_lower[name.lower()][0]}" for name in missing if len(by_lower.get(name.lower(), [])) == 1]
    return f" Column names are case-sensitive: {', '.join(pairs)}." if pairs else ""


def _near_hint(missing: list[str], visible: set[str]) -> str:
    """Suggest a unique close column for inspection without substituting it."""
    import difflib

    lowered = {column.lower() for column in visible}
    pairs = []
    for name in missing:
        if name.lower() in lowered:
            continue
        low = name.lower()
        near = sorted(column for column in visible
                      if min(len(low), len(column)) >= 5 and abs(len(low) - len(column)) <= 3
                      and (low.startswith(column.lower()) or column.lower().startswith(low)))
        if not near:
            near = [column for column in difflib.get_close_matches(name, sorted(visible), n=2, cutoff=0.85)
                    if _tails_agree(low, column.lower())]
        if len(near) == 1:
            pairs.append(f"{name} -> {near[0]}")
    return (f" Closest readable names, if each is the same variable: {', '.join(pairs)}." if pairs else "")


def _tails_agree(name: str, column: str) -> bool:
    """Check suffixes too, so a long shared prefix cannot mask different variable names."""
    import difflib
    import os

    shared = len(os.path.commonprefix([name, column]))
    tail, other = name[shared:], column[shared:]
    return not tail or not other or difflib.SequenceMatcher(None, tail, other).ratio() >= 0.6


def _step_ancestors(steps: list[dict[str, Any]]) -> dict[str, frozenset[str]]:
    """Compute transitive dependencies in topological order. Forward references raise KeyError."""

    ancestors: dict[str, frozenset[str]] = {}
    for step in steps:
        collected: set[str] = set()
        for dependency in step["depends_on"]:
            collected.add(dependency)
            collected |= ancestors[dependency]
        ancestors[step["step_id"]] = frozenset(collected)
    return ancestors


def _reject_unreadable_data_sources(steps, by_id, ancestors) -> None:
    """Prevent execution on a frame that omits declared transforms.

    An explicit source must contain every upstream producer in its lineage.
    Without one, legacy consumers can only replay recipe producers on the target.
    Native research requires a persisted binding even for replayable transforms."""

    for step in steps:
        if step["operation_id"] not in registry.STEP_CONSUMES_INPUT_FRAME:
            continue
        step_id = step["step_id"]
        if "source" not in step["spec"]:
            terminals = _required_terminals(step, by_id, ancestors)
            if not terminals:
                continue
            if len(terminals) > 1:
                hint = (f" A step reads one source, and {', '.join(terminals)} are independent. "
                        "Chain the transformations through their sources or separate their consumers.")
                if step["operation_id"] in NATIVE_RESEARCH_OPERATIONS:
                    raise OperationValidationError(
                        f"workflow step {step_id} must declare source.from_step to bind its persisted dataset "
                        "from " + ", ".join(terminals) + "." + hint
                    )
                raise OperationValidationError(
                    f"workflow step {step_id} does not declare a source, so it reads "
                    "the original table; the dataset(s) produced by "
                    + ", ".join(terminals) + " would be ignored." + hint
                )
            from_step = terminals[0]
            if not _can_inherit_input(step, by_id[from_step]):
                raise refuse(OperationValidationError,
                    f"workflow step {step_id} does not declare a source, so it reads the original table; "
                    "the indirect input cannot supply its required columns.",
                    decide="Review the projection and bind source.from_step to the intended table with all required columns."
                )
            step["spec"]["source"] = {"from_step": from_step, "output": "produced_dataset"}
            if from_step not in step["depends_on"]:
                step["depends_on"].append(from_step)
            if len(step["depends_on"]) > 1:
                from ...research_contracts import binding_note as tool_note

                tool_note(f"step {step_id}: upstream datasets form one chain ending in {from_step}, "
                          f"so it reads source {{from_step: {from_step}, output: produced_dataset}}.")
        from_step = step["spec"]["source"]["from_step"]
        producer_contract = WORKFLOW_STEP_SPEC_CONTRACTS[by_id[from_step]["operation_id"]]
        consumer_contract = WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]]
        accepted_roles = consumer_contract.accepted_dataset_kinds
        produced_role = producer_contract.produced_dataset_kind
        if accepted_roles and produced_role not in accepted_roles:
            raise OperationValidationError(
                f"workflow step {step['step_id']} cannot consume dataset role "
                f"{produced_role!r} from {from_step}; accepted roles: "
                + ", ".join(accepted_roles)
            )
        declared_lineage = {from_step} | ancestors[from_step]
        discarded = sorted(
            candidate
            for candidate in ancestors[step_id] - declared_lineage
            if by_id[candidate]["operation_id"] in registry.STEP_PRODUCES_DATASET
        )
        if discarded:
            raise OperationValidationError(
                f"workflow step {step_id} declares more than one data source: "
                f"it reads {from_step}, so the dataset(s) produced by "
                + ", ".join(discarded)
                + " would be silently discarded. A step can only have one data "
                "source; route the other transform through it."
            )


def _validate_source_commitment(step_id: str, source: Any) -> None:
    """Validate one step's declared upstream input reference."""

    if not isinstance(source, Mapping):
        raise OperationValidationError(
            f"workflow step {step_id} source must be an object. For the target table omit spec.source. "
            "For a derived table set from_step to its producer and output to produced_dataset.")
    unknown = set(source) - {"from_step", "output"}
    if unknown:
        raise OperationValidationError(
            f"workflow step {step_id} source contains unknown field(s): "
            + ", ".join(sorted(unknown))
        )
    from_step = source.get("from_step")
    if not isinstance(from_step, str) or _STEP_ID_PATTERN.fullmatch(from_step) is None:
        raise OperationValidationError(
            f"workflow step {step_id} source.from_step must name another step in this plan"
        )
    output = source.get("output")
    if not isinstance(output, str) or output not in SUPPORTED_STEP_OUTPUTS:
        raise OperationValidationError(
            f"workflow step {step_id} source.output must be one of: "
            + ", ".join(sorted(SUPPORTED_STEP_OUTPUTS))
        )


def _topological_order(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order the plan by dependency, refusing a cycle rather than looping."""

    by_id = {step["step_id"]: step for step in steps}
    state: dict[str, int] = {}
    ordered: list[dict[str, Any]] = []

    def visit(step_id: str, trail: tuple[str, ...]) -> None:
        mark = state.get(step_id, 0)
        if mark == 2:
            return
        if mark == 1:
            raise OperationValidationError(
                "workflow steps contain a dependency cycle: "
                + " -> ".join((*trail, step_id))
            )
        state[step_id] = 1
        for dependency in by_id[step_id]["depends_on"]:
            visit(dependency, (*trail, step_id))
        state[step_id] = 2
        ordered.append(by_id[step_id])

    for step in steps:
        visit(step["step_id"], ())
    return ordered
