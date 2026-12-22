"""Post-estimation as read-only workflow steps on completed model nodes.

`postestimation.<operation>` steps read a model's persisted inference kernel
(and, for marginal effects, its estimation sample from lineage); they never
refit and never change data, so a workflow of them runs under the read-only
policy and is counted in the analysis ledger as inferential.

The step contracts are generated from the post-estimation registry, so an
operation added there with its oracle data is reachable here without another
table to remember.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..postestimation.comparison_data import (
    check_model_owner, load_completed_kernel as _load_kernel, resolve_model_binding,
    resolve_model_owner as _resolve_model_binding,
)
from ..contracts.model.result_envelope_registry import declaration_for
from ..postestimation import PostestimationRefusal
from ..postestimation.estimation_data import estimation_design
from ..contracts.model.postestimation_steps import STEP_SHAPES as _STEP_SHAPES
from ..postestimation.registry import OPERATIONS, VALIDATED, run_operation

from ..contracts.common.errors import WorkflowExecutionError
from ..research_specifications import (
    MODEL_RUN_ID as _RUN_ID, POSTESTIMATION_PREFIX as OPERATION_PREFIX,
    POSTESTIMATION_DISPATCHER as DISPATCHER_KEY, model_id_from_ref, model_step_reference,
)

VALIDATOR_KEY = "postestimation"
RESULT_SCHEMA = "workbench.postestimation.result/v1"
REPORT_EFFECTS = frozenset(OPERATION_PREFIX + name for name, spec in OPERATIONS.items() if spec.report_effect)

_LR_PROPOSAL_NOTES = {
    "zh": "LR 比较同一样本上嵌套模型的似然，因此要求模型方差；稳健、聚类或抽样设计方差不适用于这个 LR。你也可以选择在原模型上做 Wald 检验，保留原来的标准误口径。",
    "en": "LR compares the likelihoods of nested models on the same sample and requires model-based variance. Robust, clustered or design-based variance is unsuitable for this LR. You can instead choose a Wald test on the original model, retaining its original covariance.",
}

def check_producer_branch(contract, spec, model, branch):
    """Apply the same consumer restrictions after binding a goal or a raw workflow."""
    from ..contracts.common.errors import OperationValidationError
    from ..contracts.model.family import model_family_contract
    from ..research_specifications import branch_covariance

    family = model["model_family"]
    covariance = (branch_covariance(model, branch, model_family_contract(family))
                  if contract.accepted_model_covariances and contract.accepts_model_family(family) else None)
    contract.require_model_settings(family, covariance)
    if degree := contract.required_polynomial_degree:
        column = spec["column"]
        if column not in branch["predictors"] or not any(
                item["column"] == column and item["degree"] == degree for item in branch.get("polynomials", ())):
            raise OperationValidationError(f"The model needs a linear term and a degree-{degree} polynomial for {column}.")
    if contract.consumes_input_frame and spec.get("source") != model.get("source"):
        raise OperationValidationError("Use the same dataset as the producing model.")


def model_reference_in_scope(root, run_id, requested, producers, contracts):
    """Prefer the selected fit, including a damaged one. Only an unowned name may refer to history."""
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
    from ..contracts.model.inference_kernel import kernel_relative_path

    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        return requested
    owner = Path(root) / "runs" / run_id
    if owner.is_symlink() or owner.resolve() != owner.absolute():
        return requested
    saved = owner / "model_results"
    paths = (saved / f"{requested}.json", saved / f"{requested}.completion.json",
             owner / kernel_relative_path(requested))
    if any(path.is_symlink() or path.exists() for path in paths):
        return requested
    candidates = [step for step in producers if (contract := contracts.get(step.get("operation_id")))
                  and contract.produces_model_branches]
    if not candidates:
        return None
    if len(candidates) == 1 and isinstance(spec := candidates[0].get("spec"), dict):
        family = spec.get("model_family")
        output = MODEL_FAMILY_CONTRACTS.get(family) if isinstance(family, str) else None
        branches = spec.get("branches")
        if (output and output.expected_artifacts[0] == requested and not spec.get("by_group")
                and isinstance(branches, list) and len(branches) == 1 and isinstance(branches[0], dict)
                and branches[0].get("branch_id") and not branches[0].get("by_group")):
            return f"step:{candidates[0]['step_id']}:{branches[0]['branch_id']}"
    return requested


def bind_model_step_dependencies(step: dict, by_id: Mapping, contracts: Mapping) -> None:
    """Declare producer edges before the workflow's cycle/order validation."""
    from ..contracts.common.errors import OperationValidationError

    for field in contracts[step["operation_id"]].model_reference_fields:
        binding = model_step_reference(step["spec"].get(field))
        if binding is None:
            continue
        producer_id, branch_id = binding
        if field.replace("_ref", "_run_id") in step["spec"]:
            raise OperationValidationError("a plan-local model reference cannot also specify a model run id")
        if producer_id == step["step_id"]:
            raise OperationValidationError(f"workflow step {step['step_id']} model reference refers to itself")
        producer = by_id.get(producer_id)
        if producer is None:
            raise OperationValidationError(f"model reference refers to unknown step: {producer_id}")
        if not contracts[producer["operation_id"]].produces_model_branches:
            raise OperationValidationError(f"step {producer_id} does not produce model branches")
        branches = producer["spec"].get("branches", [])
        branch = next((b for b in branches if b.get("branch_id") == branch_id), None)
        if branch is None:
            raise OperationValidationError(f"step {producer_id} does not declare model branch {branch_id}")
        check_producer_branch(contracts[step["operation_id"]], step["spec"], producer["spec"], branch)
        if producer_id not in step["depends_on"]:
            step["depends_on"].append(producer_id)


def postestimation_operation_id(operation: str) -> str:
    return OPERATION_PREFIX + operation


def postestimation_step_contracts() -> dict[str, Any]:
    from ..contracts.workflow.contracts import StepSpecContract

    contracts = {}
    for operation in OPERATIONS:
        summary, fields, required, types = _STEP_SHAPES[operation]
        families = sorted({family for family, op in VALIDATED if op == operation})
        contracts[postestimation_operation_id(operation)] = StepSpecContract(
            summary=(
                summary + f" Offered for: {', '.join(families)}, the families where it has been "
                "checked against a reference implementation; for any other family say it is not "
                "offered yet because that check is missing, not because the model cannot. Plan the workflow on the "
                "dataset node the model was estimated from (its parent stage, such as "
                "stage:cleaned), not on the model node; name the model in model_ref."
            ),
            fields=fields,
            required=required,
            field_types=types,
            semantic_validator_key=VALIDATOR_KEY,
            risk_class="low",
            confirmation_policy="proposal_authorization",
            output_schema_ref=RESULT_SCHEMA,
            dispatcher_key=DISPATCHER_KEY,
            effect_level="read_only",
            scope="post-estimation on a completed model",
            risk_level="none",
            reconciler_key=postestimation_operation_id(operation),
            diff_builder_key="model.post_estimation.diff.v1",
            verification_builder_key="model.post_estimation.verification.v1",
            ui_description=summary,
            consumes_input_frame=False,
            kernel_only_input=not OPERATIONS[operation].needs_estimation_data,
            model_reference_fields=tuple(name for name in fields if name.endswith("model_ref")),
            model_evidence=("kernel",),
            accepted_model_families=tuple(families),
            proposal_notes=_LR_PROPOSAL_NOTES if operation == "lr" else {},
        )
    return contracts


def validate_postestimation_spec(operation_id: str, spec: Mapping[str, Any]) -> None:
    """Shape checks at plan time; the statistics are checked when the step runs."""
    from ..contracts.common.errors import OperationValidationError

    operation = operation_id.removeprefix(OPERATION_PREFIX)
    try:
        if model_step_reference(spec.get("model_ref")) is None:
            model_id_from_ref(spec.get("model_ref"))
        if "restricted_model_ref" in spec:
            if model_step_reference(spec.get("restricted_model_ref")) is None:
                model_id_from_ref(spec.get("restricted_model_ref"))
    except Exception as exc:  # noqa: BLE001 - the model_ref message is the validation message
        raise OperationValidationError(
            "model_ref must name a model node or step:<producer>:<branch>. "
            "inspect_operation_contract(operation_id=operation.multi_step, "
            f"step_operation_ids=[{operation_id}])."
        ) from exc
    for key in ("model_run_id", "restricted_model_run_id"):
        if key in spec and not (isinstance(spec[key], str) and _RUN_ID.fullmatch(spec[key])):
            raise OperationValidationError(f"{operation_id} {key} must be a run id")
    if operation == "wald" and not spec.get("constraints"):
        raise OperationValidationError("postestimation.wald needs at least one constraint")
    if operation == "lincom" and not spec.get("terms"):
        raise OperationValidationError("postestimation.lincom needs at least one weighted coefficient")
    if operation == "margins":
        variables = spec.get("variables")
        if (not isinstance(variables, (list, tuple)) or not variables
                or not all(isinstance(item, str) and item for item in variables)):
            raise OperationValidationError("postestimation.margins needs a list of regressor names")
        if len(set(variables)) != len(variables):
            from ..refusals import refuse

            raise refuse(OperationValidationError, "Request each marginal-effect variable once.",
                         field="variables", choices=[list(dict.fromkeys(variables))])
        if spec.get("at", "average") not in ("average", "means"):
            raise OperationValidationError("postestimation.margins `at` must be average or means")


def completed_contrast(products, ref, artifact, origin, result, source, model, active_dependency=None):
    estimate, error = result.get('estimate'), result.get('std_error')
    if (result.get('operation') != 'discrete_change' or not isinstance(result.get('model_type'), str)
            or (result['model_type'], result['operation']) not in VALIDATED or result.get('scale') != 'response_probability'
            or result.get('at') != 'observed_average' or result.get('nobs') != model.get('nobs')
            or type(estimate) not in (int, float) or not -1 <= estimate <= 1
            or type(error) not in (int, float) or not math.isfinite(error) or error < 0
            or type(result.get('delta')) not in (int, float) or not math.isfinite(result['delta'])
            or result['delta'] != result.get('increment') or origin.get('run_id') != ref['run_id']
            or origin.get('sha256') != source['sha256']):
        return False
    return completed_effect(products, ref, artifact, source['sha256'], model, active_dependency)


def completed_effect(products, ref, artifact, source_digest, model, active_dependency=None):
    """Bind an effect to the executed request, producer and immutable file receipt."""
    from ..services.workflow_state import WorkflowStateStore

    try:
        wrapper = artifact.payload
        owner, result, draft = wrapper["source"], wrapper["result"], wrapper["execution"]
        workflow, step_id = owner["workflow_id"], owner["workflow_step_id"]
        state = WorkflowStateStore(products.runs.parent, workflow, create=False).current()
        if not state or state.workflow_id != workflow:
            return False
        step = state.steps[step_id]
        definition, = [item for item in draft["steps"] if item["step_id"] == step_id]
        if (wrapper["schema_version"] != "workbench.workflow.post-estimation/v1"
                or result["schema_version"] != RESULT_SCHEMA or artifact.artifact_type != "post_estimation"
                or definition["operation_id"] not in REPORT_EFFECTS
                or definition["operation_id"] != OPERATION_PREFIX + result["operation"]
                or draft["workflow_id"] != workflow or draft["plan_fingerprint"] != state.plan_fingerprint
                or draft["target"]["run_id"] != ref["run_id"] or owner["run_id"] != ref["run_id"]
                or owner["sha256"] != source_digest or artifact.inputs != (owner["artifact_id"],)
                or step.status != "completed" or step.artifact_ids != (ref["artifact_id"],)
                or step.fingerprint != owner["workflow_step_fingerprint"] or step.fingerprint != definition["fingerprint"]
                or step.result_fingerprint != artifact.sha256
                or owner["model_run_id"] != result["model_run_id"] or owner["model_artifact_id"] != result["model_id"]
                or model["model_id"] != result["model_id"] or model["model_type"] != result["model_type"]
                or type(result["nobs"]) is not int or result["nobs"] != model["nobs"] or result["nobs"] <= 0):
            return False
        if active_dependency is None:
            if state.status != "completed":
                return False
        elif state.status != "running" or active_dependency != (workflow, state.plan_fingerprint, step_id, artifact.sha256):
            return False
        spec = definition["spec"]
        binding = model_step_reference(spec["model_ref"])
        if binding:
            producer, branch = binding
            prior = state.steps[producer]
            if producer not in definition["depends_on"] or prior.status != "completed":
                return False
            fitted, = [item for item in prior.model_branches or () if item["branch_id"] == branch]
            expected = fitted["run_id"], fitted["model_id"]
        else:
            expected = spec.get("model_run_id", ref["run_id"]), model_id_from_ref(spec["model_ref"])
        if expected != (result["model_run_id"], result["model_id"]):
            return False
        if result["operation"] == "margins":
            from ..services.results_service import valid_marginal_effects

            return valid_marginal_effects(spec, result)
        return True
    except (AttributeError, OSError, ValueError, KeyError, TypeError, WorkflowExecutionError):
        return False


def check_default_model_owners(root, run_id, steps):
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    for step in steps:
        record = step if isinstance(step, Mapping) else vars(step)
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[record["operation_id"]]
        if contract.model_reference_fields:
            check_model_owner(root, run_id, record["operation_id"], contract, record["step_id"], record["spec"])


def execute_postestimation_step(
    root: Path, target_run_id: str, step: Any, *, previous: Mapping | None = None, observed=None,
) -> tuple[dict[str, Any], str, str]:
    """Run one step; returns (result, model run id, model id)."""
    operation = step.operation_id.removeprefix(OPERATION_PREFIX)
    spec = step.spec
    run_root, model_id, selected = resolve_model_binding(root, target_run_id, step, "model_ref", previous or {}, observed=observed)
    run_id = run_root.name
    kernels = [selected]
    context: dict[str, Any] = {"run_root": run_root} if operation == "discrete_change" else {}
    try:
        if operation == "lr":
            restricted_root, _, restricted = resolve_model_binding(root, target_run_id, step, "restricted_model_ref", previous or {}, observed=observed)
            kernels.append(restricted)
            from ..postestimation.comparison_data import assert_lr_comparable

            assert_lr_comparable(run_root, kernels[0], restricted_root, kernels[1])
        if OPERATIONS[operation].needs_estimation_data:
            declaration = declaration_for(str(kernels[0]["model_type"]))
            context = {
                "design": estimation_design(run_root, kernels[0]),
                "inverse_link": declaration.inverse_link if declaration is not None else None,
            }
        payload = {key: value for key, value in spec.items() if key not in {"source_artifact_fingerprint", "data_input_fingerprint"}}
        result = run_operation(operation, kernels, payload, context)
    except PostestimationRefusal as refusal:
        raise WorkflowExecutionError(refusal.message) from refusal
    result = {"schema_version": RESULT_SCHEMA, "model_run_id": run_id, **result}
    if operation == "lr":
        result["restricted_model_run_id"] = restricted_root.name
    return result, run_id, model_id
