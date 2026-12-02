"""Explicit native-IV AR computation on a verified completed model's input.

The original fit is reconstructed to recover its exact estimator-owned design;
no coefficient result, original diagnostic, or default workflow is rewritten.
"""
from __future__ import annotations

import numpy as np

from ..canonical import sha256_canonical
from ..checks.ar_cancellation import check_cancellation
from ..checks.iv_checks import _ar_region_owned
from ..engine.iv_diagnostics import iv_point_definition
from ..econometrics.runner import run_iv_2sls
from ..postestimation.core import PostestimationRefusal
from .completion_products import read_analysis_frame, sample_metadata
from .iv_model_source import bound_iv_model


def _refuse(message):
    raise PostestimationRefusal('IV_AR_BINDING_UNVERIFIED', message)


def compute_ar(run_root, model_id, expected_source, target_frame):
    """Return a supplement bound to the original result, sample and design."""
    check_cancellation()
    owner = bound_iv_model(run_root, model_id, expected_source, target_frame, _refuse, read_frame=read_analysis_frame)
    _, fitted = run_iv_2sls(owner.frame, **owner.roles, model_id=model_id, covariance=owner.covariance)
    check_cancellation()
    point = sha256_canonical(iv_point_definition(fitted.model))
    sample = sample_metadata(np.flatnonzero(fitted.model.notnull), len(owner.frame))
    if (point != owner.point_fingerprint
            or sample != owner.sample or fitted.nobs != owner.nobs):
        _refuse('Reconstructed IV inputs do not match the original design and retained rows.')
    # run_iv_2sls copies the frame and IVData copies its numerical arrays. This
    # request retains the fit locally and publishes no model or writer aliases.
    # Keep generic checks/public callers on their existing private snapshot.
    region = _ar_region_owned(fitted)
    check_cancellation()
    return {'contract': 'iv-ar.evidence.v1', 'model_id': model_id, 'model_run_id': run_root.name,
        'model_sha256': owner.model_sha256,
        'completion_sha256': owner.completion_sha256,
        'point_estimation_fingerprint': point, 'analysis_sample_fingerprint': sample['positions_sha256'],
        'covariance': owner.covariance, 'confidence_level': .95,
        'anderson_rubin_95': region,
        'scientific_validity': 'not_certified'}
