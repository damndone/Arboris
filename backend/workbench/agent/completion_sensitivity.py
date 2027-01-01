"""Copyable sensitivity fits, derived from the primary model's own specification.

Free-route no-thinking round off3 (2026-10-22): iv_weak.goal reported
``iv:sensitivity:distinct_point_estimation`` 28 times with no repair step, and
leverage.goal never refitted without its high-influence rows; both ended on the
nudge budget. The Workbench knows the primary's specification, its input
dataset and its influence diagnostic, so it offers the mechanical alternatives
as an exact workflow target and steps. Each is validated as a model.genesis step
before it is offered. Which one answers the question -- or a specification of
the Agent's own -- stays the Agent's choice.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import numpy as np
from pandas.api.types import is_datetime64_any_dtype, is_integer_dtype, is_string_dtype

from ..column_types import RECORD_KEY, run_version
from ..econometrics.fit_support import column_scales, disparate_scales

MAX_OPTIONS = 4
#: Form fields that carry no specification beyond what the options copy.
_PASSIVE_FORM_FIELDS = frozenset({RECORD_KEY, 'mode', 'model_type', 'y', 'x', 'covariance', 'model_options', 'labels',
                                  'sheet_name', 'transpose', 'focal_x', 'model_options_binding'})
_ENGINE_PATHS = {'v1': 'reference', 'v2': 'fast', 'reference': 'reference', 'fast': 'fast'}
SENSITIVITY_NEXT_STEP = (
    'A fit that changes the point estimate is missing, and a report composed before it cannot cover it. Propose '
    'the sensitivity_options entry that best answers the research question -- run_operation, operation.multi_step, '
    'with its workflow target and steps exactly as given -- or a specification of your own that the question calls '
    'for; never drop the variable the question is about. '
    'The Workbench binds the new fit as sensitivity; compose the report after it.')
#: Above this many rows the influence refit is not computed inside the completion check.
MAX_INFLUENCE_ROWS = 200_000
LEAVE_OUT_KEEPS_FLAGGED_STEP = (
    'A refit of the primary on another sample still contains observations the influence diagnostic flags, so it '
    'does not show the estimate without them. Use the sensitivity_options entry, which drops every flagged row; '
    'keep the partial refit as a further comparison if it answers the question.')
INFLUENCE_NEXT_STEP = (
    'The influence diagnostic flags observations that change the primary estimate, and no fit of the primary '
    'specification without them is bound. Propose the sensitivity_options entry for those rows (run_operation, '
    'operation.multi_step, with its workflow target and steps exactly as given), or refit the primary itself '
    'without them: same family, outcome, predictors and polynomial terms. A different functional form or an '
    'added predictor is a different specification and does not answer this requirement. Compose the report '
    'after it.')
INFLUENCE_DISCLOSURE = (
    'The high-influence refit cannot be computed for this data (see reason). State in the report that the '
    "influence diagnostic flagged observations, why no leave-out comparison was fitted, and what that means for "
    'the robustness of the primary estimate.')


def _unset(value: Any) -> bool:
    # The run form writes its defaults as strings ('[]', '0', 'false').
    return value in (None, {}, []) or (isinstance(value, str) and value.strip().lower() in {'', '[]', '0', 'false', 'none'})


def _names(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    if not isinstance(value, str) or not value.strip():
        return []
    text = value.strip()
    if text.startswith('['):
        try:
            return _names(json.loads(text))
        except json.JSONDecodeError:
            return []
    return [part.strip() for part in text.split(',') if part.strip()]


def primary_specification(project_root: Path | str, run_id: str) -> tuple[dict[str, Any], list[str]] | None:
    """``(model.genesis spec, focal predictors)`` reproducing the run's model, or ``None`` if it cannot be copied exactly."""

    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
    from ..contracts.model.result_versions import CURRENT_FIT_POLICY, FIT_POLICY_KEY
    from .workflow_contract_parts.validation import validate_model_genesis_spec

    try:
        form = json.loads((Path(project_root) / 'runs' / run_id / 'run_inputs.json').read_text(encoding='utf-8'))['form']
    except (OSError, KeyError, TypeError, ValueError):
        return None
    contract = MODEL_FAMILY_CONTRACTS.get(form.get('model_type')) if isinstance(form, dict) else None
    if contract is None:
        return None
    if FIT_POLICY_KEY in form:
        policy = form.pop(FIT_POLICY_KEY)
        if type(policy) is not int or policy != CURRENT_FIT_POLICY:
            return None
    fields = set(contract.context_spec_fields) | {"estimation_engine"}
    if any(not _unset(value) for key, value in form.items() if key not in _PASSIVE_FORM_FIELDS | fields):
        return None
    predictors = _names(form.get('x'))
    if not isinstance(form.get('y'), str) or not form['y'] or not predictors:
        return None
    spec: dict[str, Any] = {'model_family': form['model_type'],
                            'branches': [{'branch_id': 'primary', 'outcome': form['y'], 'predictors': predictors}]}
    if isinstance(form.get('covariance'), str) and form['covariance']:
        spec['covariance'] = form['covariance']
    for field in sorted(fields):
        value = form.get(field)
        if _unset(value):
            continue
        if field == 'estimation_engine':
            engine = _ENGINE_PATHS.get(value.strip().lower()) if isinstance(value, str) else None
            if engine is None:
                return None
            spec[field] = engine
            continue
        listed = _names(value)
        spec[field] = listed if isinstance(value, list) or str(value).strip().startswith('[') else value
    options = {key: value for key, value in (form.get('model_options') or {}).items() if key != 'covariance'}
    if options:
        spec['model_options'] = options
    try:
        validate_model_genesis_spec(spec)
    except Exception:
        return None
    return spec, _names(form.get('focal_x'))


def _workflow(run_id: str, dataset: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {'target': {'run_id': run_id, 'node_ref': dataset}, 'steps': steps}


def _branch_id(text: str) -> str:
    return re.sub(r'[^A-Za-z0-9_]+', '_', text).strip('_')[:60] or 'sensitivity'


def _dataset(project_root, run_id, model_id):
    from ..lineage.model_inputs import input_datasets

    lineage = input_datasets(project_root, run_id, f'model:{model_id}')
    return lineage[1][0] if lineage and len(lineage[1]) == 1 else None


def specification_options(project_root, main_ref, main) -> list[dict[str, Any]]:
    """One fit per dropped predictor, the rest of the primary's specification unchanged."""

    from .workflow_contract_parts.validation import validate_model_genesis_spec

    copied = primary_specification(project_root, main_ref['run_id'])
    dataset = _dataset(project_root, main_ref['run_id'], main.get('model_id'))
    if copied is None or dataset is None:
        return []
    spec, focal = copied
    predictors = spec['branches'][0]['predictors']
    options = []
    for name in predictors:
        if name in focal:
            continue
        branch = {**spec['branches'][0], 'branch_id': _branch_id(f'without_{name}'),
                  'predictors': [item for item in predictors if item != name]}
        alternative = {**spec, 'branches': [branch]}
        try:
            validate_model_genesis_spec(alternative)
        except Exception:
            continue
        options.append({'label': f'the primary specification without {name}',
                        'workflow': _workflow(main_ref['run_id'], dataset, [
                            {'step_id': 'sensitivity', 'operation_id': 'model.genesis', 'spec': alternative}])})
    return options


def _model_frame(project_root, run_id, model_id):
    from ..data_operations import resolve_data_column_cast_source

    dataset = _dataset(project_root, run_id, model_id)
    if dataset is None:
        return None
    try:
        _, frame = resolve_data_column_cast_source(project_root, source_run_id=run_id, source_node_id=dataset)
        return dataset, frame
    except Exception:
        return None


def _as_fitted(project_root, run_id, frame, branch):
    """The outcome and predictors with the values the run's fit read, so a date is a number of days."""
    from ..cleaning import with_fitted_dates

    used = frame[[branch['outcome'], *branch['predictors']]]
    if not any(is_datetime64_any_dtype(dtype) for dtype in used.dtypes):
        return used
    return with_fitted_dates(used, branch['predictors'], run_version(Path(project_root) / 'runs' / run_id))


def _flagged_rows(project_root, main_ref, main, threshold) -> dict[str, Any] | None:
    """The primary's sample rows whose Cook's distance exceeds the diagnostic's own threshold.

    ``None`` when the primary or its dataset cannot be resolved or nothing is flagged;
    ``{'unavailable': reason}`` when the data itself rules the refit out.
    """

    copied = primary_specification(project_root, main_ref['run_id'])
    if copied is None or not isinstance(threshold, (int, float)):
        return None
    read = _model_frame(project_root, main_ref['run_id'], main.get('model_id'))
    if read is None:
        return None
    dataset, frame = read
    spec, _ = copied
    branch = spec['branches'][0]
    used = [branch['outcome'], *branch['predictors']]
    if any(column not in frame for column in used):
        return None
    if len(frame) > MAX_INFLUENCE_ROWS:
        return {'unavailable': 'rows_above_limit'}
    projected = _as_fitted(project_root, main_ref['run_id'], frame, branch)
    projected.index = range(len(frame))
    sample = projected.dropna()
    try:
        y = sample[branch['outcome']].to_numpy(dtype=float)
        x = np.column_stack([np.ones(len(sample)), sample[branch['predictors']].to_numpy(dtype=float)])
    except (TypeError, ValueError):
        return {'unavailable': 'non_numeric_terms'}
    x /= column_scales(x) if disparate_scales(x) is not None else 1.0
    n, k = x.shape
    if n <= k + 1:
        return {'unavailable': 'degenerate_fit'}
    xtx_inv = np.linalg.pinv(x.T @ x)
    leverage = np.einsum('ij,jk,ik->i', x, xtx_inv, x)
    residuals = y - x @ (xtx_inv @ x.T @ y)
    scale = residuals @ residuals / (n - k)
    if scale <= 0 or np.any(leverage >= 1):
        return {'unavailable': 'degenerate_fit'}
    cooks = residuals ** 2 / (k * scale) * leverage / (1 - leverage) ** 2
    flagged = cooks > threshold
    count = np.count_nonzero(flagged)
    if not count:
        return None
    if count >= n - k - 1:
        return {'unavailable': 'too_many_flagged'}
    return {'spec': spec, 'branch': branch, 'dataset': dataset, 'frame': frame, 'used': used,
            'sample': sample, 'flagged': flagged}


def _partial_leave_outs(project_root, found, leave_outs):
    """Match complete outcome and predictor rows, including repeats, regardless of order."""
    if not leave_outs or found is None or 'unavailable' in found:
        return []

    from ..data_v2.rows import retains_flagged

    used = found['used']

    primary = np.ascontiguousarray(found['sample'].to_numpy(dtype=float))
    flagged = primary[found['flagged']]

    def keeps_flagged(ref, alternate):
        read = _model_frame(project_root, ref['run_id'], alternate.get('model_id'))
        if read is None or any(column not in read[1] for column in used):
            return False
        try:
            kept = _as_fitted(project_root, ref['run_id'], read[1], found['branch']).dropna().to_numpy(dtype=float)
        except (TypeError, ValueError):
            return False
        return retains_flagged(primary, flagged, kept)

    return [ref for ref, alternate in leave_outs if keeps_flagged(ref, alternate)]


def influence_comparison(project_root, main_ref, main, threshold, leave_outs):
    """Share the verified sample and Cook distances only within this check."""
    found = _flagged_rows(project_root, main_ref, main, threshold)
    partial = _partial_leave_outs(project_root, found, leave_outs)
    needs_refit = not main.get('analysis_sample_fingerprint') or len(partial) == len(leave_outs)
    return partial, needs_refit, _refit_option(main_ref, threshold, found) if needs_refit else None


def _refit_option(main_ref, threshold, found) -> dict[str, Any] | None:
    """The primary refitted without the rows whose Cook's distance exceeds the diagnostic's own threshold.

    Rows are named by a column whose values identify them (unique, no missing)
    so the subset is reviewable; without one, by their zero-based positions in
    the model's input dataset (Hy3 Auto iv_weak, 2026-10-23: no ID column, no
    option, and the gate looped). ``None`` when the primary or its dataset
    cannot be resolved; ``{'unavailable': reason}`` when the data itself rules
    the refit out, which the gate reports as a disclosure instead of looping.
    """

    if found is None or 'unavailable' in found:
        return found
    spec, branch, dataset, frame = found['spec'], found['branch'], found['dataset'], found['frame']
    used, flagged = found['used'], found['sample'].index[found['flagged']]
    identifier = next((column for column in frame.columns if column not in used
                       and frame[column].notna().all() and frame[column].is_unique
                       and (is_string_dtype(frame[column]) or is_integer_dtype(frame[column]))), None)
    refit = {**spec, 'branches': [{**branch, 'branch_id': 'without_high_influence'}],
             'source': {'from_step': 'drop_high_influence', 'output': 'produced_dataset'}}
    if identifier is not None:
        excluded = [value.item() if hasattr(value, 'item') else value for value in frame[identifier].iloc[flagged]]
        named, columns = f'{identifier}: ', [str(identifier), *used]
        subset = {'columns': columns, 'filters': [{'column': identifier, 'op': 'not_in', 'value': excluded}]}
    else:
        excluded = [int(position) for position in flagged]
        named = 'zero-based rows: '
        subset = {'columns': used, 'exclude_row_indices': excluded}
    return {'label': f"the primary specification without the {len(excluded)} rows whose Cook's distance exceeds "
                     f"{threshold:g} ({named}{', '.join(map(str, excluded[:12]))}"
                     f"{', ...' if len(excluded) > 12 else ''})",
            'workflow': _workflow(main_ref['run_id'], dataset, [
                {'step_id': 'drop_high_influence', 'operation_id': 'data.subset', 'spec': subset},
                {'step_id': 'sensitivity', 'operation_id': 'model.genesis', 'depends_on': ['drop_high_influence'],
                 'spec': refit}])}
