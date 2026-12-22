"""Model-bound public fields of the persisted IV diagnostic, in producer units."""
import math

from ...services.model_evidence import matches_completion
from ..bounds import _bounded_numeric_fields
from ..context_compiler import read_completion_artifact


def one_instrument_effective_f(weak, identification):
    """The Montiel Olea-Pflueger effective F a stored first-stage diagnostic already holds, else None.

    A just-identified fit with one endogenous regressor has one excluded instrument, and its effective F is
    the squared first-stage t under the model covariance: the stored joint statistic itself. Read from the
    persisted artifact, so saved results gain it without any artifact changing.
    """
    per_endogenous = weak.get("per_endogenous") if isinstance(weak, dict) else None
    statistic = weak.get("first_stage_statistic") if isinstance(weak, dict) else None
    if (identification == "just" and isinstance(per_endogenous, dict) and len(per_endogenous) == 1
            and type(statistic) in (float, int) and math.isfinite(statistic)):
        return float(statistic)
    return None


def selected_iv_diagnostics(run_root, model_id, *, model=None, companion=None):
    unavailable = {"status": "unavailable"}
    model = model or read_completion_artifact(run_root, model_id)
    companion = companion or read_completion_artifact(run_root, f"{model_id}.completion")
    if (not model or model.artifact_type != "model_result" or not model.payload
            or model.payload.get("model_id") != model_id or model.payload.get("model_type") != "iv_2sls"
            or not companion or companion.artifact_type != "analysis_completion_evidence"
            or not companion.payload or not {model_id, "iv_diagnostics"}.issubset(companion.inputs)):
        return unavailable
    packet = companion.payload
    hashes = packet.get("diagnostic_artifact_sha256")
    if not isinstance(hashes, dict) or not matches_completion(model_id, model.payload, packet):
        return unavailable
    doc = read_completion_artifact(run_root, "iv_diagnostics")
    if (not doc or doc.artifact_type != "model_diagnostic" or not doc.payload
            or hashes.get("iv_diagnostics") != doc.sha256):
        return unavailable
    weak = doc.payload.get("weak_instruments")
    if not isinstance(weak, dict):
        return unavailable
    numerics = ("first_stage_statistic", "first_stage_f", "threshold", "caution_threshold")
    first = _bounded_numeric_fields(weak, fields=numerics,
                                    string_fields=("test", "covariance", "reference_distribution", "verdict"))
    for key in numerics:
        if key in weak and weak[key] is None:
            first[key] = None
    if isinstance(weak.get("strength_certified"), bool):
        first["strength_certified"] = weak["strength_certified"]
    effective = one_instrument_effective_f(weak, doc.payload.get("identification"))
    if effective is not None:
        first["effective_f"] = first.get("first_stage_statistic", effective)
    result = {"status": "available", "source": {"run_id": run_root.name, "model_id": model_id,
              "artifact_id": doc.artifact_id, "sha256": doc.sha256}, "weak_instruments": first,
              **_bounded_numeric_fields(doc.payload, fields=(), string_fields=("identification",))}
    for key in ("endogeneity", "overidentification"):
        section = doc.payload.get(key)
        if isinstance(section, dict):
            result[key] = _bounded_numeric_fields(section, fields=("statistic", "pvalue", "df"),
                                                  string_fields=("test", "reference_distribution", "verdict"))
            if isinstance(section.get("applicable"), bool):
                result[key]["applicable"] = section["applicable"]
    if (model_id == "iv_2sls_1" and packet["contract"] == "analysis-completion.evidence.v2"
            and first.get("covariance") in {"robust", "heteroskedastic"}):
        from ..workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

        if "iv.first_stage" in WORKFLOW_STEP_SPEC_CONTRACTS:
            result["first_stage_table_request"] = {
                "operation_id": "operation.multi_step",
                "step": {"operation_id": "iv.first_stage",
                         "spec": {"model_ref": model_id, "model_run_id": run_root.name}},
                "scope": "For an explicit first-stage table request, target the original model dataset. "
                         "The supplement requires an unweighted robust IV and verifies its sample. "
                         "The joint Wald test measures relevance; strength remains uncertified.",
            }
    return result


def iv_coefficient_inference(run_root, model_id):
    """The fitted coefficients' covariance and reference use their own registered kernel."""
    doc = read_completion_artifact(run_root, f"inference_kernel_{model_id}")
    if (not doc or doc.artifact_type != "inference_kernel" or model_id not in doc.inputs or not doc.payload
            or doc.payload.get("contract") != "workbench.inference_kernel.v1"
            or doc.payload.get("model_type") != "iv_2sls" or doc.payload.get("model_id") != model_id):
        return None
    return {**_bounded_numeric_fields(doc.payload, fields=(),
                                      string_fields=("covariance_estimator", "reference_distribution", "df_method")),
            "source": {"run_id": run_root.name, "artifact_id": doc.artifact_id, "sha256": doc.sha256}}
