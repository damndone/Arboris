"""Average additive shifts in response probability for a completed Logit fit."""
import ctypes
import math
import re
from numbers import Real

import numpy as np

from ..native_build import NativeBuildError
from ..postestimation.comparison_data import completed_model_sample
from ..postestimation.core import PostestimationRefusal, coefficient_covariance_block
from ._native import library


def _unique_column_label(labels, name):
    """Keep a source label only when its concept identifies exactly one column."""
    value = labels.get(name) if isinstance(labels, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None

    def concept(label):
        return re.sub(r"\s*[(（][^()（）]+[)）]$", "", label.strip()).strip()

    term = concept(value)
    if not term or any(
        column != name and isinstance(other, str) and concept(other) == term
        for column, other in labels.items()
    ):
        return None
    return value


def logit_average_change(run_root, kernel, *, variable, increment):
    """Shift one raw numeric regressor on every estimation row, with equal weights."""
    if kernel.get("model_type") != "logit" or kernel.get("weights") != "none":
        raise PostestimationRefusal("UNSUPPORTED_MODEL", "an unweighted binary Logit fit is required")
    if isinstance(increment, bool) or not isinstance(increment, Real) or not math.isfinite(increment):
        raise PostestimationRefusal("INVALID_SPEC", "increment must be a finite number")
    if kernel.get("vcov_scope") != "full":
        raise PostestimationRefusal("COVARIANCE_NOT_STORED", "the full coefficient covariance is required")
    outcome, sample, _ = completed_model_sample(run_root, kernel)
    # The executed sample contains the response followed by the recorded raw predictors.
    predictors = list(sample.columns[1:])
    names = kernel["param_names"]
    if names != ["Intercept", *predictors] or variable not in predictors:
        raise PostestimationRefusal("DESIGN_MISMATCH", "a direct additive numeric predictor is required")
    beta, vcov = coefficient_covariance_block(kernel, names, "finite probability change")
    shift_column = names.index(variable)
    total = np.zeros(len(names) + 1)
    block = np.empty_like(total)
    pointer = ctypes.POINTER(ctypes.c_double)
    try:
        paired = library().arboris_logit_paired_change
    except OSError as exc:
        raise NativeBuildError("cannot load the estimation library; rebuild with native/estimation/build.py") from exc
    nobs = len(sample)
    if not nobs:
        raise PostestimationRefusal("SAMPLE_UNVERIFIED", "the estimation sample is empty")
    for start in range(0, nobs, 1024):
        stop = min(start + 1024, nobs)
        baseline = np.empty((stop - start, len(names)))
        baseline[:, 0] = 1
        for j, name in enumerate(predictors, 1):
            baseline[:, j] = sample[name].iloc[start:stop]
        changed = baseline.copy()
        changed[:, shift_column] += increment
        status = paired(len(baseline), len(names), baseline.ctypes.data_as(pointer),
                        changed.ctypes.data_as(pointer), beta.ctypes.data_as(pointer),
                        block.ctypes.data_as(pointer))
        if status:
            raise PostestimationRefusal("UNDEFINED_AT_ESTIMATE", "the paired designs have nonfinite predictions or gradients")
        total += block
    means = total / nobs
    gradient = means[1:]
    variance = float(gradient @ vcov @ gradient)
    if not np.isfinite(means).all() or not math.isfinite(variance) or variance < 0:
        raise PostestimationRefusal("UNDEFINED_AT_ESTIMATE", "the finite change or its delta-method variance is undefined")
    labels = sample.attrs.get("variable_labels")

    return {"model_id": kernel["model_id"], "model_type": "logit", "nobs": nobs,
            "outcome": outcome, "outcome_label": _unique_column_label(labels, outcome),
            "variable": variable, "variable_label": _unique_column_label(labels, variable),
            "increment": float(increment), "scale": "response_probability",
            "estimate": float(means[0]), "std_error": math.sqrt(variance),
            "covariance_estimator": kernel["covariance_estimator"]}
