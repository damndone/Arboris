"""Verify and render explicitly selected existing report evidence, without refitting."""
from __future__ import annotations

from collections import Counter

from .completion import _Products
from .completion_outcome import CHECKS_ARTIFACT_TYPE
from .completion_targets import computed_result
from .report_exploration_tables import exploration_table
from .workflow import WorkflowExecutionError

MAX_EVIDENCE_ROWS = 128
_OMIT = {'residuals', 'rows', 'values', 'retained_positions', 'ordered_positions',
         'innovations', 'conditional_series', 'root_isolation', 'polynomials'}


def validate_plan_report_sources(root, target, ordered_steps):
    """Check the existing or earlier workflow evidence a plan report can consume."""
    from ..analysis_ledger import step_category

    has_earlier_results = False
    for step in ordered_steps:
        operation_id = step["operation_id"]
        if operation_id != "report.compose":
            has_earlier_results |= step_category(operation_id) in {"model", "inferential", "descriptive", "data_change"}
            continue
        spec = step["spec"]
        refs = spec.get("result_refs")
        curve = spec.get("specification_curve")
        review = spec.get("research_review")
        if not (has_earlier_results or refs or curve or review):
            raise WorkflowExecutionError(
                f"Report step {step['step_id']} needs verified result_refs or earlier evidence-producing workflow steps."
            )
        if refs:
            collect_report_sources(root, target, refs)
        if curve:
            from .specification_curves import read_curve_snapshot

            read_curve_snapshot(root, target, curve)
        if review:
            from .report_reviews import read_review_receipts

            read_review_receipts(root, target, review)


_PROBABILITY_CHANGE_FIELDS = (
    "schema_version", "operation", "model_run_id", "model_id", "model_type", "nobs",
    "outcome", "outcome_label", "outcome_event_label", "variable", "variable_label", "delta", "increment",
    "scale", "estimate", "std_error", "covariance_estimator", "at",
    "ci_lower", "ci_upper", "level", "interval_method", "distribution", "df",
)


def _probability_change_scalars(change):
    return {k: change[k] for k in _PROBABILITY_CHANGE_FIELDS if type(change.get(k)) in (str, int, float)}


def _selected_probability_change(products, ref, artifact, source, models, active_dependency=None):
    from .completion_probability import _completed_contrast

    wrapper = artifact.payload
    owner, change = wrapper.get("source"), wrapper["result"]
    if (wrapper.get("schema_version") != "workbench.workflow.post-estimation/v1"
            or not isinstance(owner, dict) or artifact.inputs != (owner.get("artifact_id"),)
            or change.get("schema_version") != "workbench.postestimation.result/v1"
            or not all(isinstance(change.get(k), str) and change[k] for k in ("model_run_id", "model_id"))
            or owner.get("model_run_id") != change["model_run_id"] or owner.get("model_artifact_id") != change["model_id"]):
        raise WorkflowExecutionError("The selected discrete change lacks its recorded model or source binding.")
    key = (change["model_run_id"], change["model_id"])
    if models and key not in models:
        if active_dependency:
            raise WorkflowExecutionError("The selected comparison belongs to a different fit.")
        return None
    model = models.get(key)
    if not models:
        model_ref = {"run_id": key[0], "artifact_id": key[1]}
        model = products.model(model_ref, products.load(model_ref))
        if not any(a.sha256 == source.sha256 for a in products.ancestors(model_ref)):
            model = None
    if (not model or model.get("model_type") != "logit" or model.get("model_id") != key[1]
            or not _completed_contrast(products, ref, artifact, owner, change, {"sha256": source.sha256}, model, active_dependency)):
        raise WorkflowExecutionError("The selected probability change differs from its fitted model or completed result receipt.")
    return {**_probability_change_scalars(change),
            "source_run_id": ref["run_id"], "source_artifact_id": ref["artifact_id"]}


def check_report_references(root, steps):
    """Check explicit identities only. Execution verifies contents, roles and ancestry."""
    from pathlib import Path
    from ..contracts.common.errors import OperationValidationError
    from .context_compiler import bounded_context_index_ready, registered_artifact_records
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    by_run = {}
    for step in steps:
        refs = step["spec"].get("result_refs")
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[step["operation_id"]]
        if not refs or contract.reference_resolver_key != "workflow.step_artifacts":
            continue
        for index, ref in enumerate(refs):
            by_run.setdefault(ref["run_id"], {})[ref["artifact_id"]] = f"{step['step_id']}.spec.result_refs[{index}]"
    for owner, selected in by_run.items():
        run = root / "runs" / owner
        counts = Counter()
        if (Path(owner).name == owner and not owner.startswith(".") and not run.parent.is_symlink()
                and not run.is_symlink() and run.is_dir()):
            if not bounded_context_index_ready(run, max_bytes=256 * 1024):
                continue
            counts.update(key for entry in registered_artifact_records(run)
                          if isinstance(key := entry.get("artifact_id"), str) and key in selected)
        for key, field in selected.items():
            if counts[key] != 1:
                raise OperationValidationError(
                    f"{field}: select a uniquely registered run_id and artifact_id from completed results.")


def collect_report_sources(root, target, refs, *, active_dependencies=None, structured_explorations=False):
    active_dependencies = active_dependencies or {}
    products = _Products(root)
    source = products.load(target)
    if source is None or source.artifact_type not in {'raw_data', 'processed_data', 'derived_data'}:
        raise WorkflowExecutionError('Report source is unavailable or changed.')
    result = {'references': [], 'models': [], 'diagnostic_rows': [], 'omitted_diagnostic_fields': 0}
    result['exploration_tables'] = []
    result['has_ar_certification'] = False
    evidence = []
    selected_models = {}
    public_labels = None
    header_keys = []
    changes = []

    def scalars(value, path='', depth=0):
        if isinstance(value, dict) and depth < 7:
            for key, item in value.items():
                if key not in _OMIT:
                    yield from scalars(item, path + '.' + str(key) if path else str(key), depth+1)
        elif isinstance(value, list) and path.rsplit('.', 1)[-1] in {
                'components', 'defined_components', 'undefined_points', 'root_brackets', 'checks', 'thresholds'}:
            # These are short set/endpoint metadata, never observation arrays.
            result['omitted_diagnostic_fields'] += max(0, len(value)-32)
            for i, item in enumerate(value[:32]):
                yield from scalars(item, f'{path}[{i}]', depth+1)
        elif value is None or type(value) in {bool, int, float, str}:
            yield path, value

    for ref in refs:
        artifact = products.load(ref)
        if artifact is None or not any(a.sha256 == source.sha256 for a in products.ancestors(ref)):
            raise WorkflowExecutionError('A selected report result is unavailable, changed, or bound to another source.')
        if 'operation_record_id' in ref and (ref['sha256'] != artifact.sha256 or ref['artifact_type'] != artifact.artifact_type):
            raise WorkflowExecutionError('The report product differs from its approved receipt.')
        dependency = active_dependencies.get((ref["run_id"], ref["artifact_id"]))
        if dependency and (artifact.sha256 != dependency[3] or artifact.artifact_type != "post_estimation"
                           or (artifact.payload or {}).get("result", {}).get("operation") != "discrete_change"):
            raise WorkflowExecutionError("The selected comparison artifact differs from its receipt.")
        identity = {key: ref[key] for key in ['run_id', 'artifact_id', 'role']}
        identity.update({key: ref[key] for key in ('step_id', 'operation_record_id') if key in ref})
        result['references'].append({**identity, 'sha256': artifact.sha256})
        if ref['role'] in {'primary', 'sensitivity', 'model'}:
            model = products.model(ref, artifact)
            if model is None:
                raise WorkflowExecutionError('A report model reference is not a verified fitted model.')
            selected_models[(ref['run_id'], ref['artifact_id'])] = model
            if public_labels is None:
                from ..engine.capabilities import build_capabilities

                public_labels = {item['key']: item['label'] for item in build_capabilities()['model_types']}
            family = model.get('model_type') or 'Fitted model'
            label = public_labels.get(family, family.replace('_', ' '))
            if ref['role'] != 'model':
                label = f"{ref['role'].capitalize()} — {label}"
            group = model['by_group'] if isinstance(model.get('by_group'), dict) else {}
            header_keys.append((label, group.get('column'), group.get('key')))
            result['models'].append((f"{ref['run_id']}:{ref['artifact_id']}", {
                **model, 'model_label': label}))
        elif ref['role'] == 'descriptive':
            if (artifact.artifact_type != 'statistical_exploration' or not computed_result(products, ref, artifact)
                    or ('operation_record_id' not in ref and artifact.payload.get('fingerprint') != ref['fingerprint'])):
                raise WorkflowExecutionError('A required exploration is not a verified statistical result.')
            values = artifact.payload['result']
            if structured_explorations and (table := exploration_table(values, result['references'][-1])):
                result['exploration_tables'].append(table)
                continue
            if values.get('operation') == 'tabulate':
                fields = ((f"{row['variable']} = {row['value']} / {key}", row[key])
                          for row in values.get('rows', []) for key in ('count', 'percent') if key in row)
            elif 'group_by' in values and 'groups' in values:
                fields = ((f"{values['group_by']} = {group['value']} / {name}", value)
                          for group in values['groups'] for name, value in scalars(group.get('variables', {})))
            else:
                fields = scalars(values)
            evidence.append([{**identity, 'field': field, 'value': value} for field, value in fields])
        else:
            # A computed result the delivery gate binds (a descriptive exploration, a named test) must be
            # reportable, or the gate's own compose_report can never run (binary_logit.open.r1, b25d3a1b).
            if artifact.artifact_type not in {'model_diagnostic', 'analysis_completion_evidence',
                    'lmm_analysis_evidence', 'post_estimation', 'p7_analysis', 'workflow_capability_result',
                    CHECKS_ARTIFACT_TYPE} and not computed_result(products, ref, artifact):
                raise WorkflowExecutionError('A diagnostic report reference is not registered diagnostic evidence.')
            payload = artifact.payload or {}
            values = payload.get('diagnostics', payload.get('result', payload))
            if structured_explorations and artifact.artifact_type == 'statistical_exploration' and (table := exploration_table(values, result['references'][-1])):
                result['exploration_tables'].append(table)
                continue
            if isinstance(values, dict) and isinstance(values.get('anderson_rubin_95'), dict):
                result['has_ar_certification'] |= 'global_certification' in values['anderson_rubin_95']
            if (artifact.artifact_type == "post_estimation" and isinstance(payload.get("result"), dict)
                    and payload["result"].get("operation") == "discrete_change"):
                changes.append((ref, artifact, dependency))
                values = _probability_change_scalars(payload["result"])
            evidence.append([{**identity, 'field': field, 'value': value if not isinstance(value, str) else str(value)[:2000]}
                             for field, value in scalars(values)])
    totals = Counter(header_keys)
    ordinals = Counter()
    for key, (_, model) in zip(header_keys, result['models']):
        if totals[key] > 1:
            ordinals[key] += 1
            model['model_label'] += f" — specification {ordinals[key]}"
    result['observed_probability_changes'] = []
    for ref, artifact, dependency in changes:
        change = _selected_probability_change(products, ref, artifact, source, selected_models, dependency)
        if change is not None:
            result['observed_probability_changes'].append(change)
    shares = _shares([len(rows) for rows in evidence], MAX_EVIDENCE_ROWS)
    for rows, share in zip(evidence, shares):
        result['diagnostic_rows'].extend(rows[:share])
        result['omitted_diagnostic_fields'] += len(rows) - share
    return result


def _shares(sizes, total):
    """Each reference's row allowance: equal shares, a small reference's unused share passed on.

    A first-come cap gave one exploration and the fit checks all 128 rows and left the marginal
    effects, the question's answer, out of the report (binary_logit.open.r1, b25d3a1b)."""
    shares, left, pending = [0] * len(sizes), total, sorted(range(len(sizes)), key=lambda i: sizes[i])
    while pending:
        level = left // len(pending)
        index = pending.pop(0)
        shares[index] = min(sizes[index], level)
        left -= shares[index]
    return shares
