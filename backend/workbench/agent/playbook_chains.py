"""Expand supported statistical designs before normal workflow admission."""

import json
from decimal import Decimal

from ..contracts.common.errors import OperationValidationError


def fit_reference(*, session_id, command_id, source, inspected_address, playbook_id):
    """Bind the delivered source and inspected address to one command and design."""
    from ..canonical import sha256_canonical

    return sha256_canonical({"kind": "workbench.fit_reference.v1", "session_id": session_id,
                             "command_id": command_id, "source": source,
                             "inspected_address": inspected_address, "playbook_id": playbook_id})


def verify_fit_reference(repository, session_id, command_id, arguments, reference):
    from .prefetch_design import delivered_design_advice
    from .tools import ToolVisibleError

    target, pins = arguments["target"], arguments["preconditions"]
    fields = ("active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")
    if not all(isinstance(pins.get(k), str) and pins[k] for k in fields):
        raise ToolVisibleError("The current source has no complete fit address.")
    address = {"target": {k: target[k] for k in ("run_id", "node_ref")},
               "preconditions": {k: pins[k] for k in fields}}
    source = {**address["target"], "artifact_id": target["artifact_id"], "sha256": pins["source_artifact_fingerprint"]}
    receipt = delivered_design_advice(repository, session_id, source=source)
    playbook_id = arguments["changes"]["playbook"]["id"]
    if (not receipt or receipt["advice"].get("playbook_id") != playbook_id
            or fit_reference(session_id=session_id, command_id=command_id, source=source,
                             inspected_address=address, playbook_id=playbook_id) != reference):
        raise ToolVisibleError("The fit reference no longer matches the delivered design or the selected source.")


def _existing_logit_report(arguments, playbook, packet):
    facts = json.loads(packet)["context"]["observations"] if packet else {}
    model, source = facts.get("model", {}), facts.get("source", {})
    target = arguments["target"]
    variable, delta = playbook.get("variable"), playbook.get("delta")
    ref = playbook.get("model_ref")
    if (set(playbook) != {"id", "model_ref", "variable", "delta"} or model.get("model_type") != "logit"
            or not isinstance(ref, str) or not ref.startswith("model:") or ref != model.get("node_ref")
            or target.get("run_id") != source.get("run_id") or target.get("node_ref") not in (source.get("node_ref"), ref)
            or target.get("artifact_id") not in (None, source.get("artifact_id"))):
        raise OperationValidationError("Select the source-bound fitted Logit. If a fit is needed, request model.rerun separately.")
    if not isinstance(variable, str):
        raise OperationValidationError("Select a predictor by its recorded column name.")
    signed = facts.get("probability_change", {}).get(variable, {}).get(model.get("outcome"), {}).get("delta")
    if (variable not in model.get("predictors", ()) or signed is None or type(delta) not in (int, float)
            or not Decimal(str(delta)).is_finite() or Decimal(str(delta)) != Decimal(signed) or delta == 0):
        raise OperationValidationError("Confirm the predictor, recorded unit, signed change and positive outcome.")
    comparison = {"step_id": "comparison", "operation_id": "postestimation.discrete_change",
                  "spec": {"model_ref": ref, "variable": variable, "delta": delta, "at": "observed_average"}}
    report = {"step_id": "report", "operation_id": "report.compose", "depends_on": ["comparison"],
              "spec": {"required_steps": ["comparison"], "result_refs": [
                  {"run_id": source["run_id"], "artifact_id": ref.removeprefix("model:"), "role": "primary"}]}}
    return {**arguments, "changes": {"steps": [comparison, report]},
            "preconditions": {**arguments.get("preconditions", {}), "source_artifact_fingerprint": source["sha256"]}}


def expand_workflow_playbook(arguments, *, packet=None):
    changes = arguments.get("changes")
    if not isinstance(changes, dict) or "playbook" not in changes:
        return arguments
    if set(changes) != {"playbook"}:
        raise OperationValidationError("Supply either a playbook or explicit workflow steps.")
    playbook = changes["playbook"]
    if isinstance(playbook, dict) and playbook.get("id") == "logit_change_report":
        return _existing_logit_report(arguments, playbook, packet)
    if not isinstance(playbook, dict) or playbook.get("id") != "binary_response":
        raise OperationValidationError("Expected the binary_response playbook.")
    if set(playbook) - {"id", "outcome", "predictors"}:
        raise OperationValidationError("Unknown binary_response playbook field.")
    outcome = playbook.get("outcome")
    predictors = playbook.get("predictors")
    if not isinstance(outcome, str) or not outcome.strip():
        raise OperationValidationError("The playbook requires an outcome column.")
    if not isinstance(predictors, list) or not predictors or not all(
        isinstance(column, str) and column.strip() for column in predictors
    ):
        raise OperationValidationError("The playbook requires predictor columns.")
    from ..research_intents import binary_response_steps

    steps = binary_response_steps(outcome, predictors)
    return {**arguments, "changes": {"steps": steps}}
