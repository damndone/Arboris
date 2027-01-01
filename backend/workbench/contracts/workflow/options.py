"""Option declarations and owner validation for model selection and rerun requests."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

def build_negative_binomial_option_vocabulary():
    return {"version": "count-model-options/v1", "fields": {
        "dispersion": {"path": "dispersion", "type": "string", "allowed_values": ["mean", "constant"],
            "description": "mean is NB2 (Var=mu+alpha*mu^2); constant is NB1 (Var=(1+delta)*mu). Default NB2 estimates alpha by ML."},
        "alpha": {"path": "alpha", "type": "number", "exclusive_minimum": 0,
            "description": "Advanced fixed positive alpha for NB2 only; omitted or null estimates dispersion. Fixed alpha has no estimated interval or Poisson boundary LR test."}},
        "cross_field_rules": ["Fixed alpha requires dispersion mean; constant estimates delta by ML."],
        "prohibited_claims": ["Do not report fixed alpha as estimated.",
            "Ancillary alpha/delta are excluded from regression coefficient hypotheses."]}


def build_glm_nb_option_vocabulary():
    return {"version": "glm-nb-model-options/v1", "fields": {
        "alpha": {"path": "alpha", "type": "number", "exclusive_minimum": 0,
            "required": True, "description": "Explicit fixed positive alpha, never silently defaulted to 1. Use negative_binomial to estimate alpha by ML."}},
        "cross_field_rules": ["The negative binomial GLM requires explicit fixed alpha."],
        "prohibited_claims": ["Do not claim this GLM estimated alpha."]}


BuildVocabulary = Callable[[], dict[str, Any]]


def _build_ols_option_vocabulary() -> dict[str, Any]:
    from ..model.ols import HAC_DEFAULT_LAG_RULE, MAX_HAC_LAGS, OLS_COVARIANCE_VALUES

    return {
        "version": "ols-model-options/v2",
        "fields": {
            "covariance": {
                "path": "covariance",
                "type": "enum",
                "allowed_values": list(OLS_COVARIANCE_VALUES),
                "description": "OLS standard-error covariance estimator; hc3 is the default of a new analysis, robust is HC1, "
                               "hac is Newey-West (Bartlett kernel).",
            },
            "time_order": {
                "path": "time_order",
                "type": "string",
                "description": "With covariance hac only: the column that orders the observations in time.",
            },
            "hac_lags": {
                "path": "hac_lags",
                "type": "integer",
                "minimum": 0,
                "maximum": MAX_HAC_LAGS,
                "description": f"With covariance hac only, optional: the lag truncation; omitted, {HAC_DEFAULT_LAG_RULE}.",
            },
        },
        "cross_field_rules": [
            "clustered covariance requires the source model's entity_col cluster field.",
            "hac requires time_order; the time order must have no gaps or repeated periods in the rows used.",
            "hac cannot be combined with an entity_col cluster field (Driscoll-Kraay is not implemented).",
            "hac is offered for ols only; panel_ols refuses it.",
        ],
        "patch_shape_example": {"covariance": "unadjusted"},
        "prohibited_claims": [
            "Do not claim clustered covariance was used unless the source model has an entity_col.",
            "Do not translate covariance into a different estimator label.",
        ],
    }


def _panel_option_vocabulary() -> dict[str, Any]:
    from ..model.ols import PANEL_COVARIANCE_VALUES

    return {
        "version": "panel-model-options/v1",
        "fields": {
            "covariance": {"path": "covariance", "type": "enum", "allowed_values": list(PANEL_COVARIANCE_VALUES)},
            "cluster": {"path": "cluster", "type": "string", "description": "Cluster column. Defaults to the entity."},
        },
        "cross_field_rules": ["Set cluster only for clustered covariance, the default."],
        "patch_shape_example": {"covariance": "clustered"},
    }


def _option_vocabulary_builders() -> dict[str, BuildVocabulary]:
    from ..model.ols import PANEL_COVARIANCE_FAMILIES
    from .arma_garch_vocabulary import build_arma_garch_option_vocabulary
    from ..model.arma_garch import ARMA_GARCH_PACK_ID

    return {
        ARMA_GARCH_PACK_ID: build_arma_garch_option_vocabulary,
        "ols": _build_ols_option_vocabulary,
        **dict.fromkeys(PANEL_COVARIANCE_FAMILIES, _panel_option_vocabulary),
        "negative_binomial": build_negative_binomial_option_vocabulary,
        "glm:negative_binomial": build_glm_nb_option_vocabulary,
    }


def build_option_vocabulary(op_type: str) -> dict[str, Any] | None:
    """Return a pack's Agent-facing option vocabulary, or None if it declares none.

    Silence is the correct answer for packs whose editable schema already names
    every field: inventing a vocabulary there would be a second, drifting source
    of truth. Returning None keeps the platform free of per-pack branches.
    """

    builder = _option_vocabulary_builders().get(op_type)
    return builder() if builder is not None else None


PatchValidator = Callable[..., dict[str, Any]]


def draft_family(contract):
    """Include source columns declared by the runtime options owner for single-model drafts."""
    from dataclasses import replace
    from ..model.ols import PANEL_COVARIANCE_FAMILIES

    if contract.family in PANEL_COVARIANCE_FAMILIES and "cluster" not in contract.model_options_fields:
        return replace(contract, model_options_fields=(*contract.model_options_fields, "cluster"),
                       model_options_column_fields=(*contract.model_options_column_fields, "cluster"))
    return contract


def covariance_validators():
    from ..model.ols import OLS_MODEL_TYPE, PANEL_COVARIANCE_FAMILIES, validate_ols_model_options, validate_panel_model_options

    return {OLS_MODEL_TYPE: validate_ols_model_options, **dict.fromkeys(PANEL_COVARIANCE_FAMILIES, validate_panel_model_options)}


def validate_linear_options_patch(
    *, current_contract: Mapping[str, object], patch: Mapping[str, object], family: str = "ols"
) -> dict[str, object]:
    from ...model_options import merge_model_options

    merged = merge_model_options(current_contract, patch, model_type=family)
    covariance_validators()[family](merged, family=family)
    return merged


def _patch_validators() -> dict[str, PatchValidator]:
    from .arma_garch import validate_arma_garch_model_options_patch
    from ..model.arma_garch import ARMA_GARCH_PACK_ID

    return {
        ARMA_GARCH_PACK_ID: validate_arma_garch_model_options_patch,
        **{key: partial(validate_linear_options_patch, family=key) for key in covariance_validators()},
    }


def validate_model_options_patch(
    op_type: str,
    *,
    current_contract: Mapping[str, Any],
    patch: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Judge a model_options patch against the pack that owns it.

    Returns the contract the patch would produce, or None when the pack
    declares no validator. Packs raise their own structured errors, which the
    caller surfaces rather than reinterprets.
    """

    validator = _patch_validators().get(op_type)
    if validator is None:
        return None
    return validator(current_contract=current_contract, patch=patch)
