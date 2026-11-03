"""Coefficients: bounded read-only context projection."""

from __future__ import annotations
from pathlib import Path
from typing import Any
from ...artifacts import read_json
from ..bounds import _public_positive_int, _public_stat_number
from ..context_compiler import model_evidence_ref
from .requests import (
    _MAX_PUBLIC_MODEL_PREDICTORS,
)
from .summaries import (
    _bounded_by_group,
    _bounded_inference,
    _bounded_multiple_imputation,
    _fit_statistics,
    _pooled_coefficient_fields,
)

from ...services.lmm_coefficients import _lmm_published_results, _kernel_fixed_effects


def _unidentified_note(coefficient: dict[str, Any]) -> dict[str, Any]:
    """Flag a coefficient whose standard error is exactly zero.

    The least-squares pseudo-inverse still returns a number for a term that is constant
    on the analysis rows or an exact combination of the others: QRData 355 (6af0a0da
    round) read such a term as an effect of 0.00 with standard error 0. The stored
    result is unchanged; only the Agent's reading of it says what the number is.
    """
    std_error = coefficient.get("std_error")
    if isinstance(std_error, bool) or not isinstance(std_error, (int, float)) or std_error != 0:
        return {}
    return {
        "identified": False,
        "note": ("standard error is exactly 0: this term is constant on the analysis rows or an exact "
                 "combination of the other terms, so its estimate is not identified and is not an effect. "
                 "Check how the column was built."),
    }


def _public_requested_model_coefficients(
    *,
    run_id: str,
    result: dict[str, Any],
    requested_terms: tuple[str, ...],
    labeler: Any = None,
    run_root: Path | None = None,
) -> dict[str, Any] | None:
    """Project one stored result into term-specific, non-row evidence."""

    model_id = result.get("model_id")
    coefficients = result.get("coefficients")
    if not isinstance(model_id, str) or not model_id or not isinstance(coefficients, dict):
        return None

    public_coefficients: list[dict[str, Any]] = []
    missing_terms: list[str] = []
    for term in requested_terms:
        coefficient = coefficients.get(term)
        if not isinstance(coefficient, dict):
            missing_terms.append(term)
            continue
        label = labeler.label(term) if labeler is not None else term
        public_coefficients.append(
            {
                "term": term,
                **({"label": label} if label != term else {}),
                "estimate": _public_stat_number(coefficient.get("estimate")),
                "std_error": _public_stat_number(coefficient.get("std_error")),
                "p_value": _public_stat_number(coefficient.get("p_value")),
                "ci_lower": _public_stat_number(coefficient.get("ci_lower")),
                "ci_upper": _public_stat_number(coefficient.get("ci_upper")),
                "source_id": (
                    coefficient.get("source_id")
                    if isinstance(coefficient.get("source_id"), str)
                    else None
                ),
                **_pooled_coefficient_fields(coefficient),
                **_unidentified_note(coefficient),
            }
        )

    predictors = result.get("x_columns")
    public_predictors = (
        [item for item in predictors if isinstance(item, str)][:_MAX_PUBLIC_MODEL_PREDICTORS]
        if isinstance(predictors, list)
        else []
    )
    predictor_count = (
        len([item for item in predictors if isinstance(item, str)])
        if isinstance(predictors, list)
        else 0
    )
    covariance_evidence = result.get("covariance_evidence")
    covariance_evidence = (
        covariance_evidence if isinstance(covariance_evidence, dict) else {}
    )
    confidence_level = _public_probability(covariance_evidence.get("confidence_level"))
    cluster_variable = covariance_evidence.get("cluster_variable")
    cluster_count = _public_positive_int(covariance_evidence.get("cluster_count"))
    return {
        "run_id": run_id,
        "model_id": model_id,
        "model_type": result.get("model_type") if isinstance(result.get("model_type"), str) else None,
        "nobs": _public_positive_int(result.get("nobs")),
        **_fit_statistics(result),
        "df_model": _public_stat_number(result.get("df_model")),
        "df_resid": _public_stat_number(result.get("df_resid")),
        "inference": _bounded_inference(result),
        "outcome": result.get("y_column") if isinstance(result.get("y_column"), str) else None,
        "predictors": public_predictors,
        "predictors_omitted": max(predictor_count - len(public_predictors), 0),
        "entity_col": result.get("entity_col") if isinstance(result.get("entity_col"), str) else None,
        "time_col": result.get("time_col") if isinstance(result.get("time_col"), str) else None,
        "covariance": result.get("covariance") if isinstance(result.get("covariance"), str) else None,
        "covariance_estimator": (
            result.get("covariance_estimator")
            if isinstance(result.get("covariance_estimator"), str)
            else None
        ),
        "confidence_interval": {
            "level": confidence_level,
            "method": (
                covariance_evidence.get("confidence_interval_method")
                if isinstance(covariance_evidence.get("confidence_interval_method"), str)
                else None
            ),
        },
        "covariance_details": {
            "cluster_variable": cluster_variable if isinstance(cluster_variable, str) else None,
            "cluster_count": cluster_count,
            "cluster_entity": (
                covariance_evidence.get("cluster_entity")
                if isinstance(covariance_evidence.get("cluster_entity"), bool)
                else None
            ),
            # Newey-West: kernel, lag, the rule that chose it, and the time order.
            **(
                {"hac": {key: covariance_evidence["hac"].get(key)
                         for key in ("kernel", "lags", "lag_rule", "time_order")}}
                if isinstance(covariance_evidence.get("hac"), dict) else {}
            ),
        },
        "multiple_imputation": _bounded_multiple_imputation(result),
        "by_group": _bounded_by_group(result),
        "coefficients": public_coefficients,
        "missing_terms": missing_terms,
        # When a requested term is absent, name the terms that do exist, so a
        # request for `region` can find C(Q('region'))[T.2] instead of guessing.
        **(
            {
                "available_terms": [
                    {"term": str(term), "label": labeler.label(str(term)) if labeler is not None else str(term)}
                    for term in list(coefficients)[:_MAX_AVAILABLE_TERMS]
                ]
            }
            if missing_terms
            else {}
        ),
        "evidence_ref": model_evidence_ref(run_root, result, run_id=run_id),
    }


_MAX_METADATA_COLUMNS = 64


_MAX_VALUE_LABELS_PER_COLUMN = 32


_MAX_AVAILABLE_TERMS = 48


def _run_declared_labels(run_root: Path) -> dict[str, Any]:
    """The labels a run was executed with, as recorded in its inputs."""

    try:
        form = (read_json(run_root / "run_inputs.json") or {}).get("form") or {}
    except (FileNotFoundError, OSError, ValueError):
        return {}
    labels = form.get("labels") if isinstance(form, dict) else None
    return labels if isinstance(labels, dict) else {}


def _bounded_declared_metadata(labels: dict[str, Any]) -> dict[str, Any] | None:
    """Declared metadata trimmed to a size an Agent turn can carry."""

    out: dict[str, Any] = {}
    omitted: list[str] = []
    for field in ("variable_labels", "measurement_level", "user_missing_values"):
        mapping = labels.get(field)
        if isinstance(mapping, dict) and mapping:
            keys = sorted(mapping)[:_MAX_METADATA_COLUMNS]
            if len(mapping) > len(keys):
                omitted.append(field)
            out[field] = {key: mapping[key] for key in keys}
    value_labels = labels.get("value_labels")
    if isinstance(value_labels, dict) and value_labels:
        bounded: dict[str, Any] = {}
        for column in sorted(value_labels)[:_MAX_METADATA_COLUMNS]:
            mapping = value_labels[column]
            if not isinstance(mapping, dict):
                continue
            keys = sorted(mapping)[:_MAX_VALUE_LABELS_PER_COLUMN]
            if len(mapping) > len(keys):
                omitted.append(f"value_labels.{column}")
            bounded[column] = {key: mapping[key] for key in keys}
        if bounded:
            out["value_labels"] = bounded
    if not out:
        return None
    if omitted:
        out["omitted"] = omitted
    return out


def _run_term_labeler(run_root: Path) -> Any:
    from ...term_labels import TermLabeler

    labels = _run_declared_labels(run_root)
    return TermLabeler(
        variable_labels=labels.get("variable_labels") if isinstance(labels.get("variable_labels"), dict) else {},
        value_labels=labels.get("value_labels") if isinstance(labels.get("value_labels"), dict) else {},
    )


def _public_probability(value: Any) -> float | None:
    number = _public_stat_number(value)
    if number is None or not 0 < float(number) < 1:
        return None
    return float(number)

