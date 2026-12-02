"""Publish an explicitly requested first-stage supplement for a completed robust IV."""
import numpy as np

from ..canonical import sha256_canonical
from ..checks.ar_cancellation import check_cancellation
from ..engine.iv_diagnostics import iv_design_definition
from ..postestimation.core import PostestimationRefusal
from .completion_products import sample_metadata
from .iv_model_source import bound_iv_model


def _refuse(message):
    raise PostestimationRefusal("IV_FIRST_STAGE_BINDING_UNVERIFIED", message)


def _equation(stage, included_count):
    rows = []
    for i, (name, estimate, error) in enumerate(zip(stage.names, stage.coefficients, stage.standard_errors, strict=True)):
        role = "excluded_instrument"
        if i == 0:
            role = "intercept"
        elif i <= included_count:
            role = "included_exogenous"
        rows.append({"term": name, "role": role, "estimate": float(estimate), "std_error": float(error)})
    return {
        "dependent": stage.dependent,
        "coefficients": rows,
        "excluded_instruments_test": {
            "test": "wald_chi2", "reference_distribution": f"chi2({stage.wald_df})",
            "df": stage.wald_df, "statistic": stage.wald_statistic, "p_value": stage.wald_pvalue,
            "status": "available" if stage.wald_statistic is not None else "unavailable",
        },
    }


def compute_first_stage(run_root, model_id, expected_source, target_frame):
    from ..estimation_v2.iv import first_stages_frame

    check_cancellation()
    owner = bound_iv_model(run_root, model_id, expected_source, target_frame, _refuse)
    if owner.covariance not in {"robust", "heteroskedastic"}:
        raise PostestimationRefusal("IV_FIRST_STAGE_COVARIANCE_UNSUPPORTED",
                                    "The first-stage HC0 supplement requires an unweighted robust IV owner.")
    roles = owner.roles
    fit = first_stages_frame(owner.frame, **roles)
    sample = sample_metadata(fit.row_positions, len(owner.frame))
    if sample != owner.sample or owner.nobs != len(fit.row_positions):
        _refuse("The retained rows differ from the completed IV model.")

    # Match the saved producer's estimator-owned numerical inputs, including its
    # unit weights. Row positions alone cannot detect reordering or changed values.
    point = sha256_canonical(iv_design_definition(
        True, [roles["y"]], ["Intercept", *roles["exog"]], roles["endog"], roles["instruments"],
        y=fit.outcome, w=fit.included, x=fit.endogenous, z=fit.instruments,
        weights=np.broadcast_to(np.float64(1), fit.outcome.shape),
    ))
    if point != owner.point_fingerprint:
        _refuse("The first-stage design differs from the registered model design.")
    check_cancellation()
    return {
        "contract": "iv-first-stage.evidence.v1", "model_id": model_id, "model_run_id": run_root.name,
        "model_sha256": owner.model_sha256, "completion_sha256": owner.completion_sha256,
        "source": owner.source, "point_estimation_fingerprint": point,
        "analysis_sample_fingerprint": sample["positions_sha256"], "nobs": owner.nobs,
        "covariance": "HC0", "strength_certified": False,
        "equations": [_equation(stage, len(roles["exog"])) for stage in fit.first_stages],
    }
