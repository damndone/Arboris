"""Resolve workflow references against completed tables and explain unresolved session steps."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from .workflow_contract_parts.graph import REPORT_OUTSIDE_WORKFLOW

MAX_STEP_TEXT = 700
_UNKNOWN_STEPS = (re.compile(r"depends on unknown step\(s\): (.+?)\. depends_on names"),
                  re.compile(r"source refers to unknown step: (\S+)"))
_NOT_RUN = {"pending", "awaiting_confirmation", "prepared", "plan_pending"}


def only_report_steps(arguments: dict[str, Any]) -> bool:
    """The refused workflow holds report steps and nothing else."""
    changes = arguments.get("changes") if isinstance(arguments, dict) else None
    steps = changes.get("steps") if isinstance(changes, dict) else None
    return (isinstance(steps, list) and bool(steps) and arguments.get("operation_id") == "operation.multi_step"
            and all(isinstance(step, dict) and step.get("operation_id") == "report.compose" for step in steps))


def unknown_step_ids(message: str) -> list[str]:
    for pattern in _UNKNOWN_STEPS:
        if match := pattern.search(message):
            return [part.strip() for part in match.group(1).split(",") if part.strip() and "…" not in part]
    return []


def dataset_source(step_id: str) -> dict[str, str]:
    from .workflow import PERSISTED_STEP_OUTPUT

    return {"from_step": step_id, "output": PERSISTED_STEP_OUTPUT}


def earlier_step_note(message: str, revisions: Sequence[Any], status_of: Callable[[str], str]) -> str | None:
    """Name the session proposal that defines each unknown step, newest first, and how to use it here."""

    from .workflow_contracts import STEP_PRODUCES_DATASET

    notes = []
    reading = "source refers to unknown step:" in message
    for step_id in unknown_step_ids(message):
        for revision in reversed(revisions):
            step = _step(revision, step_id)
            if step is None:
                continue
            status = status_of(revision.proposal_id)
            producer = step.get("operation_id") in STEP_PRODUCES_DATASET
            if reading and not producer:
                notes.append(
                    f"Step {step_id} in proposal {revision.proposal_id} does not produce a dataset. "
                    "For derived data use the intended step's inspect_data_schema arguments from inspect_completed_operations.")
            elif status in _NOT_RUN:
                shown = json.dumps(step, ensure_ascii=False, sort_keys=True, default=str)
                notes.append(
                    f"Step {step_id} is in your proposal {revision.proposal_id}, which has not run, so this request "
                    f"cannot read it. Send one request whose changes.steps holds step {step_id} and this step"
                    + (f"; step {step_id} as you sent it: {shown}" if len(shown) <= MAX_STEP_TEXT else "")
                    + ".")
            elif producer and not reading:
                notes.append(
                    f"Step {step_id} belongs to your proposal {revision.proposal_id} ({status}). "
                    "If its single completed table in this run is the intended input, resubmit the consuming "
                    f"workflow with spec.source={json.dumps(dataset_source(step_id), ensure_ascii=False)}. "
                    "depends_on only orders steps. If ambiguous inspect_completed_operations and select the exact table.")
            else:
                notes.append(
                    f"Step {step_id} belongs to your proposal {revision.proposal_id} ({status}). "
                    "Check inspect_completed_operations. For a table use the step's inspect_data_schema arguments.")
            break
    return " ".join(notes) or None


_MISSING_COLUMNS = re.compile(r"workflow step \S+ references missing column\(s\): (.+?)\. Columns it can read")


def labelled_column_note(message: str, project_root: Any, target: Any) -> str | None:
    """Name the column behind each missing name that is the label of exactly one column of the target run."""
    from .context_tools_support.coefficients import _run_declared_labels

    match = _MISSING_COLUMNS.search(message)
    run_id = target.get("run_id") if isinstance(target, dict) else None
    if match is None or project_root is None or not isinstance(run_id, str) or not run_id or "/" in run_id:
        return None
    labels = _run_declared_labels(project_root / "runs" / run_id).get("variable_labels")
    named: dict[str, list[str]] = {}
    for column, label in (labels.items() if isinstance(labels, dict) else ()):
        named.setdefault(str(label), []).append(str(column))
    pairs = [f"{name} is the label of {named[name][0]}" for part in match.group(1).split(",")
             if len(named.get(name := part.strip(), ())) == 1]
    return f"A step takes the column name, not its label: {'; '.join(pairs)}." if pairs else None


def _columns_made_by(step: dict[str, Any]) -> set[str]:
    from .workflow_contract_parts.graph import _data_output_columns

    spec = step.get("spec") if isinstance(step.get("spec"), dict) else {}
    made = {str(recipe.get("output_name")) for recipe in spec.get("recipes") or ()
            if isinstance(recipe, dict) and recipe.get("output_name")}
    operation_id = str(step.get("operation_id") or "")
    if operation_id.startswith("data."):
        try:
            made |= _data_output_columns(operation_id, spec, set()) or set()
        except Exception:  # noqa: BLE001 - a malformed earlier step only loses this note
            pass
    return made


def earlier_column_note(message: str, revisions: Sequence[Any], status_of: Callable[[str], str]) -> str | None:
    """Name the session step that makes each missing column, and how this workflow reads its table.

    Live explore7 cs_hetero on 99e0f8691: a model step named log_wage, which an earlier proposal's
    data.feature_recipe step had made, and was refused with the columns of the original table only.
    """
    from .workflow_contracts import STEP_PRODUCES_DATASET

    match = _MISSING_COLUMNS.search(message)
    if match is None:
        return None
    missing = [part.strip() for part in match.group(1).split(",") if part.strip()]
    notes = []
    for revision in reversed(revisions):
        changes = getattr(revision, "changes", None)
        for step in (changes.get("steps") if isinstance(changes, dict) else None) or ():
            if not isinstance(step, dict) or step.get("operation_id") not in STEP_PRODUCES_DATASET:
                continue
            made = sorted(set(missing) & _columns_made_by(step))
            if not made or not isinstance(step.get("step_id"), str):
                continue
            missing = [name for name in missing if name not in made]
            status = status_of(revision.proposal_id)
            if status in _NOT_RUN:
                notes.append(f"{', '.join(made)} is made by step {step['step_id']} of your proposal "
                             f"{revision.proposal_id}, which has not run; send both steps in one request.")
            else:
                notes.append(f"{', '.join(made)} is made by step {step['step_id']} of your proposal "
                             f"{revision.proposal_id} ({status}); read its table with spec.source="
                             f"{json.dumps(dataset_source(step['step_id']), ensure_ascii=False)}.")
        if not missing:
            break
    return " ".join(notes) or None


def _reference_steps(arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """Leave malformed references intact for schema and workflow validation."""
    changes = arguments.get("changes")
    steps = changes.get("steps") if isinstance(changes, dict) else None
    if arguments.get("operation_id") != "operation.multi_step" or not isinstance(steps, list):
        return []
    for step in steps:
        if (not isinstance(step, dict) or "source" in step or not isinstance(step.get("step_id"), str)
                or not isinstance(step.get("operation_id", ""), str)):
            return []
        spec, deps = step.get("spec", {}), step.get("depends_on", [])
        if not isinstance(spec, dict) or not isinstance(deps, list) or any(not isinstance(d, str) or not d for d in deps):
            return []
        if "source" in spec:
            source = spec["source"]
            name = source.get("from_step") if isinstance(source, dict) else None
            if not isinstance(name, str) or not name or source != dataset_source(name):
                return []
    return steps


def without_completed_dependencies(arguments: dict[str, Any], completed: Callable[[], set[str]],
                                   produced: Callable[[], dict[str, set[tuple[str, str]]]] | None = None) -> dict[str, Any]:
    """Remove satisfied ordering edges only when the consumer retains its input."""
    from .tools import tool_note
    from .workflow_contracts import STEP_CONSUMES_INPUT_FRAME

    steps = _reference_steps(arguments)
    if not steps:
        return arguments
    own = {step["step_id"] for step in steps}
    finished: set[str] | None = None
    rewritten = []
    for step in steps:
        depends = step.get("depends_on", [])
        earlier = [item for item in depends if item not in own]
        read = step.get("spec", {}).get("source", {}).get("from_step")
        if not earlier or read in earlier:
            rewritten.append(step)
            continue
        finished = completed() if finished is None else finished
        if not set(earlier) <= finished:
            rewritten.append(step)
            continue
        if produced and step.get("operation_id") in STEP_CONSUMES_INPUT_FRAME:
            tables = produced()
            target = arguments.get("target") or {}
            address = (target.get("run_id"), target.get("node_ref")) if isinstance(target, dict) else None
            unbound = [name for name in earlier if name in tables and (
                len(tables[name]) != 1 or next(iter(tables[name])) != address)]
            if unbound:
                rewritten.append(step)
                tool_note(f"Step {step.get('step_id')} would ignore the dataset from {', '.join(unbound)}. "
                          "Target the verified output table or bind spec.source.from_step in one workflow.")
                continue
        rewritten.append({**step, "depends_on": [item for item in depends if item not in earlier]})
        tool_note(f"step {step.get('step_id')}: {', '.join(earlier)} already ran in this conversation, so the order "
                  "is met; removed from depends_on. Its results are read with inspect_operation_artifact.")
    if finished is None:
        return arguments
    return {**arguments, "changes": {**arguments["changes"], "steps": rewritten}}


def model_owner_from_dependencies(arguments: dict[str, Any],
                                  saved: Callable[[], dict[str, set[str]]]) -> dict[str, Any]:
    """A model reference without its run reads the run where the earlier step it depends on saved that model.

    Live explore7 binary_logit on 99e0f8691: margins named logit_1 and depended on the completed step logit_main,
    but two runs had saved a logit_1 and the step was refused for choosing between them. Only an earlier step of
    this conversation that saved that model id in exactly one run binds it.
    """
    from .postestimation_steps import model_id_from_ref, model_step_reference
    from .tools import tool_note
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    steps = _reference_steps(arguments)
    if not steps:
        return arguments
    own = {step["step_id"] for step in steps}
    known: dict[str, set[str]] | None = None
    rewritten, changed = [], False
    for step in steps:
        contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(step.get("operation_id"))
        earlier = [item for item in step.get("depends_on") or () if item not in own]
        spec = dict(step.get("spec") or {})
        for field in (contract.model_reference_fields if contract is not None and earlier else ()):
            owner = field.replace("_ref", "_run_id")
            if field not in spec or owner in spec or model_step_reference(spec[field]) is not None:
                continue
            try:
                model_id = model_id_from_ref(spec[field])
            except Exception:  # noqa: BLE001 - validation names a malformed reference
                continue
            known = saved() if known is None else known
            runs = {item.split(":", 1)[0] for name in earlier for item in known.get(name, ())
                    if ":" in item and item.split(":", 1)[1] == model_id}
            if len(runs) != 1:
                continue
            spec[owner] = next(iter(runs))
            changed = True
            tool_note(f"step {step['step_id']}: {field} {model_id} is read from run {spec[owner]}, where "
                      f"{', '.join(earlier)} saved it; set as {owner}.")
        rewritten.append({**step, "spec": spec})
    if not changed:
        return arguments
    return {**arguments, "changes": {**arguments["changes"], "steps": rewritten}}


def reading_completed_output(arguments: dict[str, Any],
                             produced: Callable[[], dict[str, set[tuple[str, str]]]]) -> dict[str, Any]:
    """Retarget only when all steps declare sources and share one unique external table in this run."""
    from .tools import tool_note
    from .workflow_contracts import STEP_CONSUMES_INPUT_FRAME

    steps = _reference_steps(arguments)
    target = arguments.get("target")
    if not steps or not isinstance(target, dict):
        return arguments
    own = {step["step_id"] for step in steps}
    sources = [step.get("spec", {}).get("source", {}).get("from_step") for step in steps]
    outside = {name for name in sources if name not in own}
    if len(outside) != 1 or None in outside:
        return arguments
    earlier = next(iter(outside))
    if any(step.get("operation_id") not in STEP_CONSUMES_INPUT_FRAME
           for step, name in zip(steps, sources) if name == earlier):
        return arguments
    tables = produced().get(earlier, set())
    if len(tables) != 1:
        return arguments
    run_id, node_ref = next(iter(tables))
    if run_id != target.get("run_id"):
        return arguments
    rewritten = []
    for step, source in zip(steps, sources):
        if source != earlier:
            rewritten.append(step)
            continue
        spec = {key: value for key, value in step["spec"].items() if key != "source"}
        depends = [item for item in step.get("depends_on") or () if item != earlier]
        rewritten.append({**step, "spec": spec, **({"depends_on": depends} if "depends_on" in step else {})})
    tool_note(f"step {earlier} ran in an earlier request of this conversation and produced {node_ref}; this "
              f"workflow reads that table as its target (was {target.get('node_ref')}).")
    return {**arguments, "target": {**target, "node_ref": node_ref}, "changes": {**arguments["changes"], "steps": rewritten}}


def _step(revision: Any, step_id: str) -> dict[str, Any] | None:
    changes = getattr(revision, "changes", None)
    steps = changes.get("steps") if isinstance(changes, dict) else None
    for step in steps or ():
        if isinstance(step, dict) and step.get("step_id") == step_id:
            return step
    return None
