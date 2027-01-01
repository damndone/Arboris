"""Stable inputs consumed at each lineage stage, excluding volatile execution details."""
from __future__ import annotations

from typing import Any

from ..column_types import RECORD_KEY
from ..contracts.model.result_versions import FIT_POLICY_KEY
from ..engine.imputation_registry import imputation_settings
from ..run_request import DESIGN_FIELDS, PREDICTION_FIELDS, TREATMENT_FIELDS


STAGE_FORM_KEYS: dict[str, list[str]] = {
    "source": [],
    "cleaning": [],
    "profile": [],
    "validation": [],
    "pre_estimation_checks": [],
    "roles": [],
    "exposure": [],
    "statistical_tests": [],
    "report": [],
    # Stages with consumed form keys:
    "routing": ["entity_col", "time_col"],
    "ytype": ["y"],
    "imputation": ["imputation"],
    # Fork point: model_type lives HERE, not upstream.
    "estimation": [
        "model_type",
        "covariance",
        "iv_endog",
        "iv_instruments",
        "entity_col",
        "time_col",
        "y",
        "x",
        "model_options",
        "model_options_binding",
        # Present only when a run is estimated by group, so existing runs keep
        # their node hashes.
        "by_group",
    ],
    "diagnostics": [
        "prediction_model_type",
        "prediction_cv_folds",
        "prediction_sampling_method",
    ],
}

_ADDITIONAL_KEYS = {
    "source": ("labels", "sheet_name", "transpose", RECORD_KEY),
    "estimation": (*DESIGN_FIELDS, *TREATMENT_FIELDS, "cs_cluster_var", "honest_did", "focal_x", "primary_estimand",
                   FIT_POLICY_KEY),
    "diagnostics": tuple(key for key in PREDICTION_FIELDS if key not in STAGE_FORM_KEYS["diagnostics"]),
    "report": ("statistical_tests",),
}

_STAGE_CONFIG_KEYS: dict[str, list[str]] = {
    "imputation": [
        "random_seed", "imputation_method", "imputation_m",
        "imputation_max_iter", "max_missing_rate",
    ],
    "diagnostics": ["random_seed"],
}


def requested_imputation(form, config):
    return imputation_settings(form.get("imputation"), config.get("imputation_method", ""), config.get("imputation_m", 5))


def op_spec_for_stage(stage_name: str, *, form: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Keep historical hashes when no optional input changes stage behavior."""
    consumed_keys = STAGE_FORM_KEYS.get(stage_name)
    if consumed_keys is None:
        return {}

    op_spec: dict[str, Any] = {
        key: form[key] for key in consumed_keys if key in form
    }

    for key in _ADDITIONAL_KEYS.get(stage_name, ()):
        value = form.get(key)
        if value or (stage_name == "diagnostics" and value is not None and value != ""):
            op_spec[key] = value

    if stage_name == "imputation" and requested_imputation(form, config)[0] == "mice":
        op_spec.update({key: form[key] for key in ("y", "x") if key in form})
        op_spec["cache_schema"] = 2

    for ckey in _STAGE_CONFIG_KEYS.get(stage_name, []):
        if ckey in config:
            op_spec[ckey] = config[ckey]

    return op_spec
