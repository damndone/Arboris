"""Verify the registered model, completion and source for explicit IV supplements."""
import hashlib
import json
from dataclasses import dataclass

import pandas as pd

from ..canonical import sha256_canonical
from ..cleaning import normalize_column_name
from ..postestimation.comparison_data import read_registered_bytes
from .completion_products import read_analysis_frame
from .pinned_run_directory import open_pinned_run_directory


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
    primary_raw = read_registered_bytes(run_root, run_root/'model_results'/f'{model_id}.json')
    completion_raw = read_registered_bytes(run_root, run_root/'model_results'/f'{model_id}.completion.json')
    primary, completion = json.loads(primary_raw), json.loads(completion_raw)
    if (primary.get('model_type') != 'iv_2sls' or primary.get('model_id') != model_id
            or completion.get('contract') != 'analysis-completion.evidence.v2'
            or completion.get('status') != 'complete' or completion.get('model_id') != model_id
            or completion.get('model_type') != 'iv_2sls'
            or completion.get('model_payload_sha256') != sha256_canonical(primary)):
        refuse('The native IV result and completion evidence are not bound.')
    with open_pinned_run_directory(run_root.parent, run_root.name) as pinned:
        inputs = pinned.read_run_inputs_snapshot().value
        source = completion['source']
        record = pinned.lmm_source_record(artifact_id=source['artifact_id'], sha256=source['sha256'])
        if record is None or record['sha256'] != source['sha256']:
            refuse('The original IV analysis data is unavailable or changed.')
        if expected_source['sha256'] == source['sha256']:
            # The workflow already loaded and bound these exact source bytes.
            frame = target_frame
        else:
            # A model branch can materialize different derived columns/data.
            # Read the original analysis input once, not as a duplicate
            # copy of the target merely to validate it.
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
    # Require a terminal owner; a completed operation receipt alone is not a fit.
    if json.loads((run_root/'run_manifest.json').read_text()).get('status') != 'completed':
        refuse('The original IV owner run has not completed.')
    summary = json.loads(read_registered_bytes(run_root, run_root/'diagnostic_summary.json'))
    identity = summary['model_identity']
    form = inputs['form']
    endog = [normalize_column_name(v) for v in json.loads(form['iv_endog'])]
    instruments = [normalize_column_name(v) for v in json.loads(form['iv_instruments'])]
    covariance = completion['diagnostics']['iv']['weak_instruments']['covariance']
    roles = dict(y=identity['y_variable'], exog=identity['x_variables'], endog=endog, instruments=instruments)
    return BoundIVModel(frame, roles, covariance, primary['nobs'], completion['sample'],
                        completion['point_estimation_fingerprint'], original,
                        hashlib.sha256(primary_raw).hexdigest(), hashlib.sha256(completion_raw).hexdigest())
