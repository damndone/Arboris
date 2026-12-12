"""Validate workflow source bindings, visible columns, and dependency order."""
from __future__ import annotations

import difflib
import json
from collections.abc import Mapping
from typing import Any

from ...contracts.common.errors import OperationValidationError
from ..bounds import head
from ...contracts.model.family import family_context_columns, model_family_contract
from ...native_research import NATIVE_RESEARCH_OPERATIONS
from .contracts import SUPPORTED_STEP_OUTPUTS, _STEP_ID_PATTERN, with_field_defaults
from . import registry
from .registry import WORKFLOW_STEP_SPEC_CONTRACTS, workflow_step_operations
from .validation import _validate_step_spec
from .vocabulary import canonical_step_spec

def _spec_columns(operation_id: str, spec: Mapping[str, Any]) -> set[str]:
    """Every source column a step spec references, for schema checking."""

    columns: set[str] = set()
    extractor_key = (
        WORKFLOW_STEP_SPEC_CONTRACTS[operation_id].column_extractor_key
        if operation_id in WORKFLOW_STEP_SPEC_CONTRACTS
        else None
    )
    if extractor_key == "statistical.explore":
        columns.update(str(item) for item in spec.get("selected_columns", []) or [])
        for item in spec.get("filters", []) or []:
            if isinstance(item, Mapping) and item.get("column"):
                columns.add(str(item["column"]))
        options = spec.get("options") or {}
        if isinstance(options, Mapping) and options.get("group_by"):
            columns.add(str(options["group_by"]))
        if options.get('frequency_weight'):
            columns.add(options['frequency_weight'])
        for plot in spec.get("plots", []) or []:
            if isinstance(plot, Mapping):
                columns.update(str(plot[key]) for key in ("x_column", "y_column") if plot.get(key))
    elif extractor_key == "statistical.derive_boolean":
        for recipe in spec.get("recipes", []) or []:
            if isinstance(recipe, Mapping) and recipe.get("source_column"):
                columns.add(str(recipe["source_column"]))
    elif extractor_key == "statistical.derive_numeric":
        for recipe in spec.get("recipes", []) or []:
            if isinstance(recipe, Mapping):
                columns.update(
                    str(column) for column in recipe.get("input_columns", []) or []
                )
    elif extractor_key == "statistical.derived_group_summarize":
        columns.update(str(item) for item in spec.get("summarize_columns", []) or [])
        for group in spec.get("groups", []) or []:
            if isinstance(group, Mapping) and group.get("source_column"):
                columns.add(str(group["source_column"]))
    elif extractor_key == "model.genesis":
        columns.update(
            family_context_columns(model_family_contract(spec.get("model_family")), spec)
        )
        if isinstance(spec.get("by_group"), str) and spec["by_group"]:
            columns.add(spec["by_group"])
        for branch in spec.get("branches", []) or []:
            if isinstance(branch, Mapping):
                if branch.get("outcome"):
                    columns.add(str(branch["outcome"]))
                columns.update(str(item) for item in branch.get("predictors", []) or [])
                # Derived-term sources are real source columns too; leaving them
                # out let a typo in a dummy or polynomial column reach execution.
                columns.update(str(item) for item in branch.get("categorical", []) or [])
                for entry in branch.get("polynomials", []) or []:
                    if isinstance(entry, Mapping) and entry.get("column"):
                        columns.add(str(entry["column"]))
    elif extractor_key == "model.post_estimation":
        if spec.get("column"):
            columns.add(str(spec["column"]))
        for selector in spec.get("term_selectors", []) or []:
            if isinstance(selector, Mapping) and selector.get("column"):
                columns.add(str(selector["column"]))
    elif extractor_key and extractor_key.startswith("data."):
        operation = extractor_key.removeprefix("data.")
        from ...data_operation_registry import get_data_operation

        declared = get_data_operation(operation)
        if declared is not None:
            columns.update(declared.referenced_columns(spec))
        elif operation == "feature_recipe":
            columns.update(str(item) for item in spec.get("inputs", []) or [])
    elif extractor_key == "statistical.named_test":
        from ...statistical_tests import TEST_FAMILIES

        columns.update(TEST_FAMILIES[operation_id.removeprefix("test.")].request.referenced_columns(spec))
    elif extractor_key == "prediction.model":
        if spec.get("y"):
            columns.add(str(spec["y"]))
        columns.update(str(item) for item in spec.get("x", []) or [])
        for field_name in ("entity_column", "group_column", "time_column"):
            if spec.get(field_name):
                columns.add(str(spec[field_name]))
    elif extractor_key == "data_preparation.imputation":
        columns.update(str(item) for item in spec.get("columns", []) or [])
    elif extractor_key == "data_preparation.resampling":
        if spec.get("target_column"):
            columns.add(str(spec["target_column"]))
        columns.update(str(item) for item in spec.get("feature_columns", []) or [])
    elif extractor_key == "model.time_series.recipe":
        options = spec.get("model_options") or {}
        if isinstance(options, Mapping):
            for field_name in ("time_column", "value_column"):
                if options.get(field_name):
                    columns.add(str(options[field_name]))
        for field_name in ("time_column", "value_column"):
            if spec.get(field_name):
                columns.add(str(spec[field_name]))
    elif extractor_key == "model.auto":
        for branch in spec.get("branches", []) or []:
            if isinstance(branch, Mapping):
                if branch.get("outcome"):
                    columns.add(str(branch["outcome"]))
                columns.update(str(item) for item in branch.get("predictors", []) or [])
                columns.update(str(item) for item in branch.get("categorical", []) or [])
                for entry in branch.get("polynomials", []) or []:
                    if isinstance(entry, Mapping) and entry.get("column"):
                        columns.add(str(entry["column"]))
        columns.update(str(item) for item in spec.get("context_columns", []) or [])
    elif extractor_key == "p7.pack":
        from ..p7_pack_registry import p7_pack_registry

        operation = p7_pack_registry.get(operation_id)
        columns.update(
            operation.extract_columns(
                {
                    "operation_id": operation_id,
                    "input_mode": spec.get("input_mode"),
                    "column_bindings": spec.get("column_bindings"),
                    "options": spec.get("options"),
                }
            )
        )
    elif extractor_key == "workflow_capability":
        from ..workflow_capability_adapters import validated_step_request

        request = validated_step_request(operation_id, spec, WORKFLOW_STEP_SPEC_CONTRACTS[operation_id].capability_adapter)
        for value in request["column_bindings"].values():
            if isinstance(value, str) and value:
                columns.add(value)
            elif isinstance(value, list):
                columns.update(
                    str(item) for item in value if isinstance(item, str) and item
                )
    return columns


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


def _with_single_values(operation_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """A required field that allows exactly one value carries no choice: an omitted one takes that value.

    input_mode ("frame") was omitted 8 times in the 172d65cd and 3724e8b2 rounds although the index showed it.
    A supplied value is still checked against the enum, so a wrong one is refused as before.
    """

    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    if contract is None:
        return spec
    filled = {name: values[0] for name in contract.required
              if name not in spec and len(values := tuple(contract.field_enums.get(name) or ())) == 1}
    return {**spec, **filled} if filled else spec


_SHAPE_PROBLEMS = (" is not a field here", " is required", " must be one of", "unsupported field", " must be a ")


def _with_step_fields(operation_id: str, error: OperationValidationError) -> OperationValidationError:
    """Append the step's published fields to a refusal about its shape, so one retry can be right.

    In the 55ce11c1 round 21 of 24 field-name refusals came without the Agent having read the contract.
    Semantic refusals (a degree out of range, a missing column) keep their text unchanged.
    """

    from .signature import published_step_signature

    text = str(error)
    if not any(marker in text for marker in _SHAPE_PROBLEMS):
        return error
    signature = published_step_signature(operation_id)
    return OperationValidationError(f"{text}. Fields of {operation_id}: {signature}.") if signature else error


def _source_hint(step_id: str, producers: list[str], ancestors: Mapping[str, set[str]]) -> str:
    """The exact source to write, or how to chain producers that a single source cannot all read.

    The 2026-11-02 rounds had 4-9 such refusals each; one (QRData 390) was followed by a second refusal
    for declaring the last of two independent producers, which discards the other.
    """

    last = [step for step in producers if not any(step in ancestors[other] for other in producers if other != step)]
    if len(last) == 1:
        source = json.dumps({"from_step": last[0], "output": "produced_dataset"})
        return f' Add "source": {source} to the spec of {step_id}.'
    return (f" A step reads one source, and {', '.join(last)} are independent: make one of them read the other "
            f"through its own source, then give {step_id} the source of the last one.")


def _with_step_level_source(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    """Move a `source` written beside `spec` into it, where the composition seam reads it.

    The 3f281a47 round wrote it beside `spec` in QRData 355 and 390. The place is the only thing
    wrong and there is one reading of it; two different sources, one in each place, are still refused.
    """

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


def _infer_source_from_single_producer(step: dict[str, Any], by_id: Mapping[str, dict[str, Any]]) -> None:
    """A sourceless step whose depends_on names exactly one dataset producer reads that producer.

    The 3f281a47 round had 8 of 24 refusals of this one shape (QRData 104, 106, 355, 368, 380, 381):
    the step named its producer in depends_on and left out source. Without a source it would read the
    original table and drop the producer's dataset, which _reject_unreadable_data_sources refuses with
    exactly this source as the fix. Legacy consumers can replay a declared recipe. Native research
    results bind to persisted datasets so the saved request and graph identify the frame used.
    A step depending on two producers still has to choose.
    """

    if "source" in step["spec"] or step["operation_id"] not in registry.STEP_CONSUMES_INPUT_FRAME:
        return
    producers = [dependency for dependency in step["depends_on"]
                 if dependency in by_id and by_id[dependency]["operation_id"] in registry.STEP_PRODUCES_DATASET]
    if len(producers) != 1:
        return
    producer_operation = by_id[producers[0]]["operation_id"]
    if (producer_operation in registry.STEP_REPLAYABLE_BY_RECIPE
            and step["operation_id"] not in NATIVE_RESEARCH_OPERATIONS):
        return
    step["spec"]["source"] = {"from_step": producers[0], "output": "produced_dataset"}


def _declared_ancestry(by_id: Mapping[str, dict[str, Any]]) -> dict[str, frozenset[str]]:
    """Transitive depends_on per step before ordering: unknown ids are skipped and a cycle is cut, both
    being refused later with their own messages."""

    resolved: dict[str, frozenset[str]] = {}

    def visit(step_id: str, trail: frozenset[str]) -> frozenset[str]:
        if step_id in resolved:
            return resolved[step_id]
        collected: set[str] = set()
        for dependency in by_id[step_id]["depends_on"]:
            if dependency in by_id and dependency not in trail and dependency != step_id:
                collected.add(dependency)
                collected |= visit(dependency, trail | {step_id})
        resolved[step_id] = frozenset(collected)
        return resolved[step_id]

    for step_id in by_id:
        visit(step_id, frozenset())
    return resolved


def _infer_source_from_one_lineage(step: dict[str, Any], by_id: Mapping[str, dict[str, Any]],
                                   ancestry: Mapping[str, frozenset[str]]) -> None:
    """A sourceless step whose named producers form one chain reads the last producer of that chain.

    Panels qr55 of 2026-12-09/10 (qrdata 354, 390): hourly_wage, then log_hourly_wage reading it, and a model
    with depends_on [hourly_wage, log_hourly_wage] was refused for want of a source although only one table
    holds both columns. Applies only where the step would otherwise be refused for reading the original table:
    the producers named in depends_on must have exactly one that no other named producer descends from, and every
    unreplayable producer upstream of the step must lie in that one's lineage. Independent producers still refuse.
    """

    if "source" in step["spec"] or step["operation_id"] not in registry.STEP_CONSUMES_INPUT_FRAME:
        return
    native_research = step["operation_id"] in NATIVE_RESEARCH_OPERATIONS
    unbound = {candidate for candidate in ancestry[step["step_id"]]
               if by_id[candidate]["operation_id"] in registry.STEP_PRODUCES_DATASET
               and (native_research or by_id[candidate]["operation_id"] not in registry.STEP_REPLAYABLE_BY_RECIPE)}
    if not unbound:
        return
    named = [dependency for dependency in dict.fromkeys(step["depends_on"])
             if dependency in by_id and by_id[dependency]["operation_id"] in registry.STEP_PRODUCES_DATASET]
    last = [candidate for candidate in named
            if not any(candidate in ancestry[other] for other in named if other != candidate)]
    if len(last) != 1 or not unbound <= {last[0]} | ancestry[last[0]]:
        return
    accepted = WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]].accepted_dataset_kinds
    produced = WORKFLOW_STEP_SPEC_CONTRACTS[by_id[last[0]]["operation_id"]].produced_dataset_kind
    if accepted and produced not in accepted:
        return
    from ..tools import tool_note

    step["spec"]["source"] = {"from_step": last[0], "output": "produced_dataset"}
    tool_note(f"step {step['step_id']}: no source; {', '.join(named)} form one chain ending in {last[0]}, whose table "
              f"holds every earlier transformation, so it reads source {{from_step: {last[0]}, output: produced_dataset}}.")


def validate_workflow_steps(
    steps: Any,
    *,
    available_columns: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Validate an Agent-composed plan: identity, DAG, specs, and schema."""

    if not isinstance(steps, list) or not steps:
        raise OperationValidationError("workflow steps must be a non-empty list")
    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for entry in steps:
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
        if operation_id not in workflow_step_operations():
            raise OperationValidationError(
                f"workflow step {step_id} operation_id is unsupported: {operation_id!r}"
            )
        spec = entry.get("spec")
        if not isinstance(spec, Mapping):
            raise OperationValidationError(f"workflow step {step_id} spec must be an object")
        depends_on = entry.get("depends_on", [])
        if not isinstance(depends_on, list) or any(
            not isinstance(item, str) or not item for item in depends_on
        ):
            raise OperationValidationError(f"workflow step {step_id} depends_on must be step ids")
        # `source` is a composition-level field owned by the workflow, not by
        # any one operation's spec contract, so it is validated here and kept
        # out of the per-operation validator that would reject it as unknown.
        # Keyed on presence, not on truthiness: an explicit `"source": None` is
        # a malformed commitment and must be rejected, never silently dropped.
        declares_source = "source" in spec
        source_commitment = spec.get("source")
        operation_spec = {key: value for key, value in spec.items() if key != "source"}
        if declares_source:
            _validate_source_commitment(step_id, source_commitment)
            # The commitment is only meaningful if the executor is handed the
            # frame it resolves. On an operation that resolves its own data the
            # reference would validate, resolve, pass every integrity check, and
            # then be discarded -- an accepted declaration with no effect, which
            # is the shape this seam exists to eliminate. Close the contract on
            # the consuming side too.
            if operation_id not in registry.STEP_CONSUMES_INPUT_FRAME:
                raise OperationValidationError(
                    f"workflow step {step_id} operation {operation_id} does not read "
                    "a workflow input frame, so it cannot declare a source. Operations "
                    "that can: " + ", ".join(sorted(registry.STEP_CONSUMES_INPUT_FRAME))
                )
        operation_spec = canonical_step_spec(str(operation_id), operation_spec, step_id)
        operation_spec = with_field_defaults(WORKFLOW_STEP_SPEC_CONTRACTS.get(str(operation_id)), operation_spec)
        operation_spec = _with_single_values(str(operation_id), operation_spec)
        try:
            _validate_step_spec(str(operation_id), operation_spec)
        except OperationValidationError as exc:
            raise _with_step_fields(str(operation_id), exc) from exc
        normalized_spec = operation_spec
        if declares_source:
            normalized_spec["source"] = {
                "from_step": source_commitment["from_step"],
                "output": source_commitment["output"],
            }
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

    # Resolve source commitments before `_topological_order` runs: until the
    # reference is folded into depends_on, neither the ordering nor the cycle
    # refusal can see that edge at all.
    by_id = {step["step_id"]: step for step in normalized}
    from ..postestimation_steps import bind_model_step_dependencies

    for step in normalized:
        bind_model_step_dependencies(step, by_id, WORKFLOW_STEP_SPEC_CONTRACTS)
    for step in normalized:
        _infer_source_from_single_producer(step, by_id)
    ancestry = _declared_ancestry(by_id)
    for step in normalized:
        _infer_source_from_one_lineage(step, by_id, ancestry)
    for step in normalized:
        # Keyed on presence for the same reason the spec check above is: an
        # explicit `source: null` was already refused, so a missing key here
        # means the step declared no source rather than a malformed one.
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
                f"workflow step {step['step_id']} source refers to unknown step: {from_step}"
            )
        if producer["operation_id"] not in registry.STEP_PRODUCES_DATASET:
            raise OperationValidationError(
                f"workflow step {step['step_id']} source refers to {from_step}, which "
                f"does not produce a dataset: {producer['operation_id']}. Steps that "
                "produce a dataset: " + ", ".join(sorted(registry.STEP_PRODUCES_DATASET))
            )
        producer_contract = WORKFLOW_STEP_SPEC_CONTRACTS[producer["operation_id"]]
        consumer_contract = WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]]
        accepted_roles = consumer_contract.accepted_dataset_kinds
        produced_role = producer_contract.produced_dataset_kind
        if accepted_roles and produced_role not in accepted_roles:
            raise OperationValidationError(
                f"workflow step {step['step_id']} cannot consume dataset role "
                f"{produced_role!r} from {from_step}; accepted roles: "
                + ", ".join(accepted_roles)
            )
        # Consuming a step's output is an ordering constraint, so the reference
        # becomes a real dependency. Reusing depends_on means the existing
        # topological sort, cycle refusal, fail-closed gating and
        # dependency_fingerprints all cover chained steps with no new machinery.
        if from_step not in step["depends_on"]:
            step["depends_on"] = [*step["depends_on"], from_step]

    known = {step["step_id"] for step in normalized}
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
    # Takes the ordered plan, not the raw one: ancestor resolution depends on it.
    _reject_unreadable_data_sources(ordered)

    if available_columns is not None:
        available = {str(column) for column in available_columns}
        # Each source commitment names a dataset branch, so column visibility
        # is branch-local rather than a mutable global set.  Sibling steps that
        # all consume `first` must see the columns published by `first`, not
        # whichever sibling happened to be validated immediately before them.
        output_columns: dict[str, set[str] | None] = {}
        ancestors = _step_ancestors(ordered)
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
                # Preserve the established sourceless replay contract for the
                # two declaration-defined column derivations.  They are not
                # persisted source branches, so their declared output columns
                # are the only ancestor state a sourceless consumer can see.
                for ancestor_id in ancestors[step["step_id"]]:
                    ancestor = next(
                        candidate
                        for candidate in ordered
                        if candidate["step_id"] == ancestor_id
                    )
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
            if step["operation_id"] == "statistical.derive_boolean":
                result_visible.update(
                    str(recipe["output_name"]) for recipe in step["spec"]["recipes"]
                )
            if step["operation_id"] == "statistical.derive_numeric":
                outputs = {
                    str(recipe["output_name"]) for recipe in step["spec"]["recipes"]
                }
                collisions = sorted(outputs & input_visible)
                if collisions:
                    raise OperationValidationError(
                        "derive_numeric output column already exists: " + ", ".join(collisions)
                    )
                result_visible.update(outputs)
            if step["operation_id"].startswith("data."):
                result_visible = _data_output_columns(
                    step["operation_id"], step["spec"], input_visible
                )
            output_columns[step["step_id"]] = result_visible
    for step in ordered:
        if WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]].reference_resolver_key != "workflow.model_branch":
            continue
        matches = sum(
            branch["branch_id"] == step["spec"]["branch_id"]
            for producer in (by_id[key] for key in step["depends_on"])
            if WORKFLOW_STEP_SPEC_CONTRACTS[producer["operation_id"]].produces_model_branches
            for branch in producer["spec"]["branches"]
        )
        if matches != 1:
            raise OperationValidationError(
                f"workflow step {step['step_id']} needs exactly one direct model dependency declaring its branch_id. "
                "Bind the matching model step with depends_on in this workflow."
            )
    return ordered


READABLE_COLUMNS_SHOWN = 60


def _readable_columns(missing: list[str], visible: set[str]) -> str:
    """Every readable column, or when there are more than READABLE_COLUMNS_SHOWN, the ones closest to the missing names.

    A cut list must say so: an Agent read a silently cut list as the whole table and reported that a column it
    needed did not exist (QRData 171, r_heel_pain, 80 columns).
    """
    if len(visible) <= READABLE_COLUMNS_SHOWN:
        return ", ".join(sorted(visible)) + "."

    def closeness(column: str) -> float:
        return max(difflib.SequenceMatcher(None, column.lower(), name.lower()).ratio() for name in missing)

    shown, more = head(sorted(sorted(visible), key=closeness, reverse=True), READABLE_COLUMNS_SHOWN)
    return (", ".join(shown) + f"; {more} more not shown (inspect_data_schema lists "
            "every column).")


def _case_hint(missing: list[str], visible: set[str]) -> str:
    """Name the column a missing one differs from only by case (QRData 381: fullAfter for fullafter)."""

    by_lower: dict[str, list[str]] = {}
    for column in visible:
        by_lower.setdefault(column.lower(), []).append(column)
    pairs = [f"{name} -> {by_lower[name.lower()][0]}" for name in missing if len(by_lower.get(name.lower(), [])) == 1]
    return f" Column names are case-sensitive: {', '.join(pairs)}." if pairs else ""


def _near_hint(missing: list[str], visible: set[str]) -> str:
    """Name the one readable column a missing name is close to, for the Agent to check, never to substitute.

    Replay of 22ee4cf2 (qrdata 403): the data truncates names (acciaiuol, castellan) and the Agent wrote them
    in full. A name is near one column when one is a prefix of the other (the shorter of at least five
    characters, at most three apart) or when difflib finds exactly one match at 0.85.
    """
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
    """Two names that differ after a shared prefix are the same variable only if the differing parts are close.

    Panel 80dc0464, qrdata 222: residual_hf was offered residual_rh and residual_cp residual_slp, different
    variables that share only the prefix residual_. An extension (plcg2, plcg) is left to the overall match.
    """
    import difflib
    import os

    shared = len(os.path.commonprefix([name, column]))
    tail, other = name[shared:], column[shared:]
    return not tail or not other or difflib.SequenceMatcher(None, tail, other).ratio() >= 0.6


def _step_ancestors(steps: list[dict[str, Any]]) -> dict[str, frozenset[str]]:
    """Transitive dependencies per step, from an already topologically ordered plan.

    The ordering is a real precondition, so it is enforced structurally rather
    than by a comment: every dependency is resolved before the step that names
    it, and an unordered input raises KeyError on the spot instead of recursing.
    """

    ancestors: dict[str, frozenset[str]] = {}
    for step in steps:
        collected: set[str] = set()
        for dependency in step["depends_on"]:
            collected.add(dependency)
            collected |= ancestors[dependency]
        ancestors[step["step_id"]] = frozenset(collected)
    return ancestors


def _reject_unreadable_data_sources(steps: list[dict[str, Any]]) -> None:
    """Refuse plans whose declared transforms could not all reach the step reading them.

    Two shapes, one failure: a step estimating on data that is not what the plan
    reads as its input, with nothing going red.

    First, a step that commits to `source` reads exactly that dataset at
    execution time, so any *other* dataset-producing ancestor it declares is
    computed and then dropped without a word -- the author reads the plan as
    "both transforms applied" and gets one of them. Ancestors of the declared
    source are exempt: they are how that dataset was built, so they are already
    inside the frame the step reads.

    Second, a step that declares *no* source is served by the runtime's replay
    path, which reconstructs its ancestors by re-applying their specs to the
    workflow target. That path only knows how to replay
    STEP_REPLAYABLE_BY_RECIPE. Any other dataset producer upstream of it would
    simply be skipped, and the step would run against the original table while
    the plan says otherwise. Today the two sets are equal so this cannot happen;
    the rule exists so that the day P3 adds a transform without wiring it up,
    the plan fails to compile rather than quietly reporting the wrong number.

    Native research needs a persisted frame binding when an ancestor produced
    a dataset, including recipe producers that legacy consumers can replay.
    """

    by_id = {step["step_id"]: step for step in steps}
    ancestors = _step_ancestors(steps)

    for step in steps:
        # Ordering/model dependencies do not imply data consumption. A kernel
        # consumer reads its explicit model reference; only frame consumers
        # can silently lose an upstream dataset through the replay path.
        if step["operation_id"] not in registry.STEP_CONSUMES_INPUT_FRAME:
            continue
        step_id = step["step_id"]
        if "source" not in step["spec"]:
            native_research = step["operation_id"] in NATIVE_RESEARCH_OPERATIONS
            unbound = sorted(
                candidate
                for candidate in ancestors[step_id]
                if by_id[candidate]["operation_id"] in registry.STEP_PRODUCES_DATASET
                and (native_research or by_id[candidate]["operation_id"] not in registry.STEP_REPLAYABLE_BY_RECIPE)
            )
            if unbound and native_research:
                raise OperationValidationError(
                    f"workflow step {step_id} must declare source.from_step to bind its persisted dataset "
                    "from " + ", ".join(unbound) + "." + _source_hint(step_id, unbound, ancestors)
                )
            if unbound:
                raise OperationValidationError(
                    f"workflow step {step_id} does not declare a source, so it reads "
                    "the original table; the dataset(s) produced by "
                    + ", ".join(unbound)
                    + " would be ignored. Declare source.from_step to read them."
                    + _source_hint(step_id, unbound, ancestors)
                )
            continue
        from_step = str(step["spec"]["source"]["from_step"])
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
        raise OperationValidationError(f"workflow step {step_id} source must be an object")
    unknown = set(source) - {"from_step", "output"}
    if unknown:
        raise OperationValidationError(
            f"workflow step {step_id} source contains unknown field(s): "
            + ", ".join(sorted(unknown))
        )
    # Held to the same pattern as step_id itself: an id that could never name a
    # step is a format error, and reporting it later as an unresolvable
    # reference would point the author at a missing step rather than the typo.
    from_step = source.get("from_step")
    if not isinstance(from_step, str) or _STEP_ID_PATTERN.fullmatch(from_step) is None:
        raise OperationValidationError(
            f"workflow step {step_id} source.from_step must name another step in this plan"
        )
    output = source.get("output")
    if output not in SUPPORTED_STEP_OUTPUTS:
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
