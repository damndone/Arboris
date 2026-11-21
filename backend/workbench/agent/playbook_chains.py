"""Expand supported statistical designs before normal workflow admission."""

from ..contracts.common.errors import OperationValidationError


def expand_workflow_playbook(arguments):
    changes = arguments.get("changes")
    if not isinstance(changes, dict) or "playbook" not in changes:
        return arguments
    if set(changes) != {"playbook"}:
        raise OperationValidationError("Supply either a playbook or explicit workflow steps.")
    playbook = changes["playbook"]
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
    steps = []
    for step_id, family in (("primary", "logit"), ("sensitivity", "probit")):
        spec = {"model_family": family, "branches": [
            {"branch_id": "main", "outcome": outcome, "predictors": list(predictors)}]}
        steps.append({"step_id": step_id, "operation_id": "model.genesis", "spec": spec})
    steps.append({"step_id": "margins", "operation_id": "postestimation.margins",
                  "depends_on": ["primary"], "spec": {
                      "model_ref": "step:primary:main", "variables": list(predictors), "at": "average"}})
    sources = ["primary", "sensitivity", "margins"]
    steps.append({"step_id": "report", "operation_id": "report.compose", "depends_on": sources,
                  "spec": {"required_steps": list(sources)}})
    return {**arguments, "changes": {"steps": steps}}
