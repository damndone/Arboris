"""Which post-estimation operations are offered for which model families.

An operation needs two things before it is offered for a family: the model
must provide the interfaces it reads (checked from the kernel at run time),
and the pair must have been validated against a reference implementation. The
second is recorded here, pair by pair, with its fixture cases or a completed-run
oracle test exercising the registered operation. Coverage grows by adding oracle data, not by writing code.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .core import PostestimationRefusal, _require_interface, lincom, lr_test, nlcom, wald_test
from .margins import marginal_effects

ORACLE_FIXTURE = "tests/fixtures/postestimation/oracle.json"


@dataclass(frozen=True)
class OperationSpec:
    operation: str
    #: How many kernels the operation reads (LR compares two models).
    kernels: int
    run: Callable[..., dict[str, Any]]
    #: Whether the operation also reads the estimation sample (from lineage).
    needs_estimation_data: bool = False
    #: Kernel interfaces it reads besides the coefficients and covariance.
    requires: tuple[str, ...] = ()
    report_effect: bool = False


def _run_wald(kernels: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    return wald_test(kernels[0], spec.get("constraints"))


def _run_lincom(kernels: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    return lincom(kernels[0], spec.get("terms"), constant=spec.get("constant", 0.0), level=spec.get("level", 0.95))


def _run_nlcom(kernels: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    return nlcom(kernels[0], spec.get("expression"), level=spec.get("level", 0.95))


def _run_lr(kernels: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    return lr_test(kernels[0], kernels[1])


def _run_margins(kernels: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    variables = spec.get("variables")
    if isinstance(variables, str) or not isinstance(variables, Sequence):
        raise PostestimationRefusal("INVALID_SPEC", "variables must be a list of regressor names")
    return marginal_effects(
        kernels[0], context["design"], inverse_link=context.get("inverse_link"),
        variables=list(variables), at=spec.get("at", "average"), level=spec.get("level", 0.95),
    )


def _run_discrete_change(kernels: Sequence[Mapping[str, Any]], spec: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    from ..estimation_v2.finite_change import logit_average_change
    from ..native_build import NativeBuildError

    run_root = context.get("run_root")
    if not isinstance(run_root, Path):
        raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "discrete_change needs the completed model's owner run")
    if "model_run_id" in spec and spec["model_run_id"] != run_root.name:
        raise PostestimationRefusal("MODEL_BINDING_CHANGED", "model_run_id differs from the resolved owner run")
    if spec.get("at", "observed_average") != "observed_average":
        raise PostestimationRefusal("INVALID_SPEC", "discrete_change supports at=observed_average")
    try:
        result = logit_average_change(run_root, kernels[0], variable=spec.get("variable"), increment=spec.get("delta"))
    except NativeBuildError as exc:
        raise PostestimationRefusal("NATIVE_BUILD_REQUIRED", str(exc)) from exc
    return {**result, "operation": "discrete_change", "model_run_id": run_root.name,
            "delta": result["increment"], "at": "observed_average"}


OPERATIONS: Mapping[str, OperationSpec] = {
    "wald": OperationSpec("wald", 1, _run_wald),
    "lincom": OperationSpec("lincom", 1, _run_lincom),
    "nlcom": OperationSpec("nlcom", 1, _run_nlcom),
    "lr": OperationSpec("lr", 2, _run_lr, requires=("loglik",)),
    "discrete_change": OperationSpec("discrete_change", 1, _run_discrete_change, requires=("coef_vcov",), report_effect=True),
    "margins": OperationSpec("margins", 1, _run_margins, needs_estimation_data=True, report_effect=True),
}

COMPLETED_RUN_ORACLES = {
    ("logit", "discrete_change"): "tests/test_v192_engine_discrete_change.py::test_registered_contrast_matches_base_r",
    ("ordinal_logit", "lr"): "tests/test_v192_ordinal_fit.py::test_compare_at_the_same_point_as_the_external_solvers",
}

#: A case is "<family key>.<result key>"; `ols_robust` is the OLS fit with
#: HC1 covariance, `ols_hc3` with HC3 and `ols_cluster` the CR1 fit, validated separately because
#: their covariances and degrees of freedom differ.
VALIDATED: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("ols", "wald"): (
        "ols.wald_joint", "ols.wald_shifted", "ols_robust.wald_joint", "ols_robust.wald_shifted",
        "ols_cluster.wald_joint", "ols_cluster.wald_shifted", "ols_hc3.wald_joint", "ols_hc3.wald_shifted",
    ),
    ("ols", "lincom"): ("ols.lincom", "ols_robust.lincom", "ols_hc3.lincom"),
    ("ols", "nlcom"): ("ols.nlcom", "ols_robust.nlcom", "ols_hc3.nlcom"),
    ("ols", "lr"): ("ols.lr_drop_x2_x3",),
    ("ols", "margins"): ("ols.margins", "ols_hc3.margins"),
    ("logit", "wald"): ("logit.wald_joint", "logit.wald_shifted"),
    ("logit", "lincom"): ("logit.lincom",),
    ("logit", "nlcom"): ("logit.nlcom",),
    ("logit", "lr"): ("logit.lr_drop_x2_x3",),
    **{pair: () for pair in COMPLETED_RUN_ORACLES},
    ("logit", "margins"): ("logit.margins",),
    ("probit", "wald"): ("probit.wald_joint", "probit.wald_shifted"),
    ("probit", "lincom"): ("probit.lincom",),
    ("probit", "nlcom"): ("probit.nlcom",),
    ("probit", "lr"): ("probit.lr_drop_x2_x3",),
    ("probit", "margins"): ("probit.margins",),
    ("poisson", "wald"): ("poisson.wald_joint", "poisson.wald_shifted"),
    ("poisson", "lincom"): ("poisson.lincom",),
    ("poisson", "nlcom"): ("poisson.nlcom",),
    ("poisson", "lr"): ("poisson.lr_drop_x2_x3",),
    ("poisson", "margins"): ("poisson.margins",),
    ("negative_binomial", "wald"): ("negative_binomial.wald_joint", "negative_binomial.wald_shifted"),
    ("negative_binomial", "lincom"): ("negative_binomial.lincom",),
    ("ordinal_logit", "wald"): ("ordinal_logit.wald_joint",),
    ("ordinal_logit", "lincom"): ("ordinal_logit.lincom",),
    ("multinomial_logit", "wald"): ("multinomial_logit.wald_joint",),
    ("multinomial_logit", "lincom"): ("multinomial_logit.lincom",),
    # Tight IRLS plus final-point EIM now matches the R logit/Poisson references.
    **{
        (family, operation): tuple(f"{prefix}.{case}" for case in cases)
        for family, prefix in (("glm:binomial", "glm_binomial"), ("glm:poisson", "glm_poisson"),
                               ("glm:negative_binomial", "glm_negative_binomial"))
        for operation, cases in (("wald", ("wald_joint", "wald_shifted")),
            ("lincom", ("lincom",)), ("nlcom", ("nlcom",)),
            ("lr", ("lr_drop_x2_x3",)), ("margins", ("margins",)))
    },
    # v1.8.11: 2SLS against Stata's ivregress (no LR: 2SLS has no likelihood).
    ("iv_2sls", "wald"): ("iv_2sls.wald_joint", "iv_2sls.wald_shifted"),
    ("iv_2sls", "lincom"): ("iv_2sls.lincom",),
    ("iv_2sls", "nlcom"): ("iv_2sls.nlcom",),
    # v1.8.11: fixed-effects panel and TWFE DID, clustered by entity, against
    # Stata's xtreg, fe vce(cluster): F(q, G - 1) and t(G - 1).
    **{
        (family, operation): tuple(f"{family}.{case}" for case in cases)
        for family in ("panel_ols", "did")
        for operation, cases in (("wald", ("wald_joint", "wald_shifted")), ("lincom", ("lincom",)), ("nlcom", ("nlcom",)))
    },
    # v1.8.11: LMM fixed effects on the GLS covariance, against lme4 vcov() and
    # Stata mixed (REML and ML, random intercept and slope). LR stays closed:
    # the kernel cannot certify matching random structures or interior variances.
    # Margins uses population fixed effects, never empirical-Bayes random effects.
    ("linear_mixed_effects", "wald"): ("linear_mixed_effects.wald_joint", "linear_mixed_effects.wald_shifted"),
    ("linear_mixed_effects", "lincom"): ("linear_mixed_effects.lincom",),
    ("linear_mixed_effects", "nlcom"): ("linear_mixed_effects.nlcom",),
    ("linear_mixed_effects", "margins"): ("linear_mixed_effects.margins",),
}


def validated_operations(model_type: str) -> list[str]:
    return [operation for (family, operation) in VALIDATED if family == model_type]


def require_validated(model_type: str, operation: str) -> None:
    if operation not in OPERATIONS:
        raise PostestimationRefusal(
            "UNKNOWN_OPERATION", f"{operation} is not a post-estimation operation; use one of {', '.join(OPERATIONS)}"
        )
    if (model_type, operation) not in VALIDATED:
        offered = validated_operations(model_type)
        raise PostestimationRefusal(
            "NOT_YET_VALIDATED",
            f"{operation} has not yet been checked against a reference implementation for "
            f"{model_type} models, so it is not offered yet. What is missing is that check, not "
            "the model's ability: "
            + (f"for this model, {', '.join(offered)} are available." if offered
               else "no post-estimation operation has been validated for this model yet."),
        )


def require_supported_kernels(operation: str, kernels: Sequence[Mapping[str, Any]], *, complete=True) -> OperationSpec:
    """Check saved interfaces before family coverage for both one selected model and a complete call."""
    spec_def = OPERATIONS.get(operation)
    if spec_def is None:
        require_validated("", operation)
    if complete and len(kernels) != spec_def.kernels:
        raise PostestimationRefusal(
            "WRONG_MODEL_COUNT", f"{operation} compares {spec_def.kernels} model(s), got {len(kernels)}"
        )
    # A model that cannot support the operation at all (2SLS has no
    # likelihood) is told so, rather than that a check is still missing.
    for kernel in kernels:
        for interface in spec_def.requires:
            _require_interface(kernel, interface, operation)
    for kernel in kernels:
        require_validated(str(kernel.get("model_type")), operation)
    if "loglik" in spec_def.requires:
        from ..contracts.model.result_envelope_registry import declaration_for

        for kernel in kernels:
            owner = declaration_for(kernel.get("model_type"))
            if owner and owner.kernel_likelihood_since and not kernel.get("likelihood_definition"):
                raise PostestimationRefusal("LIKELIHOOD_UNVERIFIED",
                                            "The saved likelihood predates verification. Refit both models as new analyses.")
    return spec_def


def run_operation(
    operation: str,
    kernels: Sequence[Mapping[str, Any]],
    spec: Mapping[str, Any],
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one operation after the validation gate; the kernels decide the rest.

    ``context`` carries what an operation reads besides the kernels: for
    marginal effects, the estimation ``design`` and the family's declared
    ``inverse_link``.
    """
    spec_def = require_supported_kernels(operation, kernels)
    if spec_def.needs_estimation_data and not (context or {}).get("design"):
        raise PostestimationRefusal(
            "ESTIMATION_DATA_UNAVAILABLE", f"{operation} needs the model's estimation data"
        )
    return spec_def.run(kernels, spec, context or {})
