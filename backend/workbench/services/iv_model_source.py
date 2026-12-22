"""Verify the registered model, completion and source for explicit IV supplements."""
import json
from dataclasses import dataclass

import pandas as pd

from ..cleaning import normalize_column_name
from .model_evidence import completed_fit
from .completion_products import read_analysis_frame
from .pinned_run_directory import PinnedRunError, open_pinned_run_directory


@dataclass
class BoundIVModel:
    frame: pd.DataFrame
    roles: dict
    covariance: str
    nobs: int
    sample: dict
    point_fingerprint: str
    source: dict
    model_sha256: str
    completion_sha256: str


def bound_iv_model(run_root, model_id, expected_source, target_frame, refuse, *, read_frame=read_analysis_frame):
    if model_id != 'iv_2sls_1':
        refuse('This diagnostic is offered only for a completed native iv_2sls model.')
    try:
        fit = completed_fit(run_root, model_id)
    except (PinnedRunError, OSError, ValueError, KeyError, TypeError):
        refuse('The native IV result and completion evidence are not bound.')
    primary, completion = fit["model"].payload, fit["completion"].payload
    if primary["model_type"] != "iv_2sls":
        refuse('The native IV result does not match the requested method.')
    with open_pinned_run_directory(run_root.parent, run_root.name) as pinned:
        inputs = pinned.read_run_inputs_snapshot().value
        source = completion['source']
        record = pinned.lmm_source_record(artifact_id=source['artifact_id'], sha256=source['sha256'])
        if record is None or record['sha256'] != source['sha256']:
            refuse('The original IV analysis data is unavailable or changed.')
        if expected_source['sha256'] == source['sha256']:
            frame = target_frame
        else:
            selected = pinned.read_lmm_analysis_source(artifact_id=source['artifact_id'], sha256=source['sha256'])
            if selected is None:
                refuse('The original IV analysis input cannot be opened with its registered binding.')
            frame = read_frame(*selected)
    original = {'run_id': run_root.name, 'artifact_id': source['artifact_id'], 'sha256': source['sha256']}
    target = {key: expected_source[key] for key in original}
    parent = inputs.get('dataset_source') or {}
    parent_binding = {'run_id': parent.get('source_run_id'), 'artifact_id': parent.get('source_artifact_id'),
                      'sha256': parent.get('source_sha256')}
    if target not in (original, parent_binding):
        refuse('The workflow target is not the fixed IV analysis source.')
    identity = fit["diagnostic"].payload["model_identity"]
    form = inputs['form']
    endog = [normalize_column_name(v) for v in json.loads(form['iv_endog'])]
    instruments = [normalize_column_name(v) for v in json.loads(form['iv_instruments'])]
    covariance = completion['diagnostics']['iv']['weak_instruments']['covariance']
    roles = dict(y=identity['y_variable'], exog=identity['x_variables'], endog=endog, instruments=instruments)
    return BoundIVModel(frame, roles, covariance, primary['nobs'], completion['sample'],
                        completion['point_estimation_fingerprint'], original,
                        fit["model"].sha256, fit["completion"].sha256)
