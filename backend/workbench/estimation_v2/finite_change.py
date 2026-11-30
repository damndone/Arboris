"""Average additive shifts in response probability for a completed Logit fit."""
import ctypes
import math
import re
import sys
from numbers import Real

import numpy as np

from ..native_build import NativeBuildError
from ..postestimation.comparison_data import visit_completed_model_sample
from ..postestimation.core import PostestimationRefusal, _single_inference, coefficient_covariance_block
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


def _binary_event_label(frame):
    """Read the direct numeric response's two code labels from its Parquet schema."""
    labels = frame.attrs.get("value_labels")
    levels = labels.get(frame.columns[0]) if isinstance(labels, dict) else None
    if not isinstance(levels, dict) or levels.keys() != {"0", "1"}:
        return None
    if any(not isinstance(label, str) or not label.strip() for label in levels.values()):
        return None
    if levels["0"].strip().casefold() == levels["1"].strip().casefold():
        return None
    return levels["1"]


def _pointwise_interval(kernel, estimate, std_error):
    distribution = kernel.get("reference_distribution")
    if std_error == 0 or distribution not in ("z", "t"):
        return {}
    reference = {"distribution": distribution}
    if distribution == "t":
        df = kernel.get("df_resid")
        if (isinstance(df, bool) or not isinstance(df, (int, float))
                or not 0 < df <= sys.float_info.max):
            return {}
        reference["df"] = df

    inference = _single_inference(kernel, estimate, std_error, level=0.95)
    lower, upper = inference["ci"]
    if not math.isfinite(lower) or not math.isfinite(upper):
        return {}
    return {**reference, "ci_lower": lower, "ci_upper": upper, "level": inference["level"],
            "interval_method": "pointwise_delta_wald"}


def logit_average_change(run_root, kernel, *, variable, increment):
    """Shift one raw numeric regressor on every estimation row, with equal weights."""
    if kernel.get("model_type") != "logit" or kernel.get("weights") != "none":
        raise PostestimationRefusal("UNSUPPORTED_MODEL", "an unweighted binary Logit fit is required")
    if isinstance(increment, bool) or not isinstance(increment, Real) or not math.isfinite(increment):
        raise PostestimationRefusal("INVALID_SPEC", "increment must be a finite number")
    if kernel.get("vcov_scope") != "full":
        raise PostestimationRefusal("COVARIANCE_NOT_STORED", "the full coefficient covariance is required")
    names = kernel["param_names"]
    predictors = names[1:]
    if names[:1] != ["Intercept"] or variable not in predictors:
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
    # Accumulate the same 1024 complete rows per native call regardless of the
    # physical Parquet batch boundaries, preserving the original summation order.
    baseline = np.empty((1024, len(names)))
    baseline[:, 0] = 1.0
    pending = 0
    first_batch = True
    event_label = None
    observed_codes = set()

    def accumulate(rows):
        changed = rows.copy()
        changed[:, shift_column] += increment
        status = paired(len(rows), len(names), rows.ctypes.data_as(pointer),
                        changed.ctypes.data_as(pointer), beta.ctypes.data_as(pointer),
                        block.ctypes.data_as(pointer))
        if status:
            raise PostestimationRefusal("UNDEFINED_AT_ESTIMATE", "the paired designs have nonfinite predictions or gradients")
        np.add(total, block, out=total)

    def consume(frame):
        nonlocal pending, first_batch, event_label
        if first_batch:
            event_label = _binary_event_label(frame)
            first_batch = False
        if event_label is not None:
            response = frame.iloc[:, 0]
            # The product Logit formula uses a numeric response unchanged.
            # Exclude booleans, categorical codes, and any other encodings.
            if response.dtype.kind in "iuf" and response.isin((0, 1)).all():
                observed_codes.update(response.unique())
            else:
                event_label = None
        if list(frame.columns[1:]) != predictors:
            raise PostestimationRefusal("DESIGN_MISMATCH", "a direct additive numeric predictor is required")
        start = 0
        while start < len(frame):
            count = min(len(frame) - start, len(baseline) - pending)
            for j, name in enumerate(predictors, 1):
                baseline[pending:pending + count, j] = frame[name].iloc[start:start + count]
            pending += count
            start += count
            if pending == len(baseline):
                accumulate(baseline)
                pending = 0

    outcome, labels, nobs = visit_completed_model_sample(run_root, kernel, consume)
    if not nobs:
        raise PostestimationRefusal("SAMPLE_UNVERIFIED", "the estimation sample is empty")
    if pending:
        accumulate(baseline[:pending])
    means = total / nobs
    gradient = means[1:]
    variance = float(gradient @ vcov @ gradient)
    if not np.isfinite(means).all() or not math.isfinite(variance) or variance < 0:
        raise PostestimationRefusal("UNDEFINED_AT_ESTIMATE", "the finite change or its delta-method variance is undefined")

    event = {"outcome_event_label": event_label} if event_label and observed_codes == {0, 1} else {}
    estimate, std_error = float(means[0]), math.sqrt(variance)
    interval = _pointwise_interval(kernel, estimate, std_error)
    return {**event, **interval, "model_id": kernel["model_id"], "model_type": "logit", "nobs": nobs,
            "outcome": outcome, "outcome_label": _unique_column_label(labels, outcome),
            "variable": variable, "variable_label": _unique_column_label(labels, variable),
            "increment": float(increment), "scale": "response_probability",
            "estimate": estimate, "std_error": std_error,
            "covariance_estimator": kernel["covariance_estimator"]}
