"""Verify native time-series products against their registered data snapshot.

This reader never fits a model or changes files. The Agent receives only the
projection; raw source bytes stay behind the compiler/service boundary.
"""
from __future__ import annotations

import numpy as np

from workbench.api_errors import WorkbenchAPIError
from workbench.canonical import sha256_canonical
from workbench.data_operations.frames import read_registered_table
from workbench.native_io import canonical_array_sha256
from workbench.engine.packs.time_series.completion import input_fingerprint, ordered_positions
from workbench.engine.packs.time_series.input import prepare_time_series
from workbench.services.pinned_run_directory import open_pinned_run_directory, LmmPersistenceError, PinnedRunError


ARIMA_OPERATION = "time_series.arima"
GARCH_OPERATION = "model.time_series.arma_garch"
ESTIMATION_OPERATIONS = frozenset({ARIMA_OPERATION, GARCH_OPERATION})


def read_arima_completion(run_root, artifact):
    if artifact.artifact_type != 'p7_analysis':
        return None
    payload = artifact.payload or {}
    if payload.get('schema_version') != 'workbench.workflow.p7-pack/v1':
        return None
    source, envelope = payload.get('source') or {}, payload.get('result') or {}
    if not isinstance(source, dict) or not isinstance(envelope, dict):
        return None
    if (source.get('run_id') != run_root.name or source.get('operation_id') != ARIMA_OPERATION
            or source.get('artifact_id') not in artifact.inputs
            or envelope.get('contract') != 'time_series.pack.result' or envelope.get('status') != 'completed'
            or envelope.get('operation_id') != ARIMA_OPERATION):
        return None
    result = envelope.get('result') or {}
    if not isinstance(result, dict):
        return None
    native, policy = result.get('analysis_evidence') or {}, result.get('policy') or {}
    if not isinstance(native, dict) or not isinstance(policy, dict):
        return None
    if native.get('contract') != 'time-series.completion.v1' or native.get('model_type') != 'arima':
        return None
    try:
        with open_pinned_run_directory(run_root.parent, run_root.name) as pinned:
            snapshot = pinned.read_lmm_analysis_source(artifact_id=source.get('artifact_id'))
        if snapshot is None or snapshot[0]['sha256'] != source.get('sha256'):
            return None
        record, raw = snapshot
        frame = read_registered_table(run_root, record['path'], raw)
        prepared = prepare_time_series(frame, time_column=native['time_column'],
            value_columns=[result['value_column']], time_order=policy['time_order'])
        fingerprint = input_fingerprint(prepared)
        positions = ordered_positions(frame, prepared)
        definition = {'input': fingerprint, 'order': policy['order'], 'seasonal_order': policy['seasonal_order'], 'trend': policy['trend']}
        if (native.get('input_fingerprint') != fingerprint or native.get('ordered_positions') != positions
                or native.get('nobs') != prepared.n_observations or native['nobs'] != envelope['n_observations']
                or native.get('point_estimation_fingerprint') != sha256_canonical(definition)
                or native.get('analysis_sample_fingerprint') != sha256_canonical(positions)):
            return None
        coefficients = native['coefficients']
        if (not isinstance(coefficients, dict) or set(coefficients) != set(result['parameters']) or not all(
                isinstance(row, dict) and
                row['estimate'] == result['parameters'][term] and type(row.get('std_error')) in {float, int}
                and np.isfinite(row['std_error']) and row['std_error'] >= 0 for term, row in coefficients.items())):
            return None
    except (OSError, ValueError, KeyError, TypeError, LmmPersistenceError, PinnedRunError):
        return None
    if native.get('converged') is not True:
        return None
    model = {**native, 'model_id': artifact.artifact_id}
    diagnostic = {'contract': 'time-series.completion.v1', 'model_id': artifact.artifact_id,
                  'diagnostics': {'time_series': native['diagnostics']}}
    return model, diagnostic


def read_garch_completion(run_root, artifact):
    """Verify the full-sample child, never promote the training-only parent."""
    from workbench.contracts.model.arma_garch import ArmaGarchAnalysisContract
    from workbench.engine.packs.arma_garch.input import prepare_arma_garch_input, ROW_ID_COLUMN
    from workbench.engine.packs.arma_garch.completion import input_and_point_fingerprints, POINT_FIELDS
    from workbench.engine.packs.arma_garch.errors import ArmaGarchInputError
    import hashlib
    import json

    try:
        payload = artifact.payload or {}
        if artifact.artifact_type == 'workflow_capability_result':
            source, envelope = payload.get('source'), payload.get('result')
            if (payload.get('schema_version') != 'workbench.workflow.capability/v1'
                    or not isinstance(source, dict) or not isinstance(envelope, dict)
                    or source.get('run_id') != run_root.name or source.get('artifact_id') not in artifact.inputs
                    or source.get('operation_id') != GARCH_OPERATION
                    or envelope.get('operation_id') != GARCH_OPERATION
                    or envelope.get('status') != 'completed'
                    or hashlib.sha256(json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                        separators=(',', ':'), allow_nan=False).encode()).hexdigest() != payload.get('result_sha256')):
                return None
            result = envelope.get('result')
            source_ids = [source['artifact_id']]
        elif artifact.artifact_type == 'model_result':
            result, source, source_ids = payload, None, artifact.inputs
        else:
            return None
        if not isinstance(result, dict) or result.get('model_type') != 'time_series.arma_garch' or len(source_ids) != 1:
            return None
        child = result['production_child']
        native = child['analysis_evidence']
        summary = child['refit_summary']
        if not all(isinstance(v, dict) for v in [native, summary, native['diagnostics'], summary['analysis_evidence']]):
            return None
        if (native['contract'] != 'garch.completion.v1' or native['model_type'] != 'time_series.arma_garch'
                or child['result_role'] != 'production_final_child' or child['parent_result_id'] != result['model_id']
                or child['result_id'] != native['model_id']
                or child['fit_scope'] != 'all_available_observations' or native['fit_scope'] != child['fit_scope']
                or summary['fit_scope'] != child['fit_scope'] or summary['converged'] is not True
                or native['converged'] is not True or summary['finite_parameters'] is not True
                or summary['analysis_evidence']['coefficients'] != native['coefficients']
                or any(native['diagnostics'].get(k) != v for k,v in summary['analysis_evidence']['diagnostics'].items())):
            return None
        spec = child['next_forecast']['frozen_spec']
        if native['frozen_spec'] != spec or any(spec[k] != result['selected_specification'][k] for k in POINT_FIELDS):
            return None
        with open_pinned_run_directory(run_root.parent, run_root.name) as pinned:
            snapshot = pinned.read_lmm_analysis_source(artifact_id=source_ids[0])
        if snapshot is None or source and snapshot[0]['sha256'] != source.get('sha256'):
            return None
        record, raw = snapshot
        from ..column_types import applying, recorded_version
        from ..contracts.model.result_versions import applying_fit_policy, fit_policy
        from ..lineage.recorded_inputs import verify_recorded_inputs
        from ..user_missing import apply_user_missing
        from .server_run_artifacts import read_saved_run_inputs
        from .run_lifecycle import read_run_manifest

        contract = ArmaGarchAnalysisContract.from_dict(native['analysis_contract'])
        inputs = read_saved_run_inputs(run_root) if source is None else {}
        if inputs is None:
            return None
        form = inputs.get("form", {})
        if not isinstance(form, dict):
            return None
        with applying_fit_policy(form), applying(recorded_version(inputs)):
            raw_upload = record["path"].startswith("raw_snapshot/") and fit_policy() >= 6
            if raw_upload:
                verify_recorded_inputs(run_root.name, read_run_manifest(run_root), inputs)
            frame = read_registered_table(run_root, record["path"], raw,
                                          literal_column=contract.value_column if raw_upload else None)
            if raw_upload and (labels := form.get("labels")):
                if not isinstance(labels, dict):
                    return None
                frame, _ = apply_user_missing(frame, labels.get("user_missing_values", {}))
            prepared = prepare_arma_garch_input(frame, contract)
        if native['nobs'] != len(prepared.transformed_view) or native['nobs'] != summary['nobs']:
            return None
        fingerprint, point = input_and_point_fingerprints(prepared, spec)
        if (native['input_fingerprint'] != fingerprint or native['point_estimation_fingerprint'] != point
                or native['analysis_sample_fingerprint'] != canonical_array_sha256(prepared.transformed_view[ROW_ID_COLUMN])):
            return None
        coefficients = native['coefficients']
        if (not isinstance(coefficients, dict) or not coefficients or not all(
                isinstance(row, dict) and all(type(row[k]) in {int, float} and np.isfinite(row[k])
                    for k in ['estimate', 'std_error']) and row['std_error'] >= 0 for row in coefficients.values())):
            return None
        if not isinstance(native['diagnostics'], dict):
            return None
    except (OSError, ValueError, KeyError, TypeError, LmmPersistenceError, PinnedRunError, ArmaGarchInputError, WorkbenchAPIError):
        return None
    model = {**native, 'model_id': artifact.artifact_id + ':production-final'}
    diagnostic = {'contract': 'garch.completion.v1', 'model_id': model['model_id'],
                  'diagnostics': {'garch': native['diagnostics']}}
    return model, diagnostic
