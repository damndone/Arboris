"""Verify and render explicitly selected existing report evidence, without refitting."""
from __future__ import annotations

from collections import Counter

from ..contracts.common.errors import WorkflowExecutionError
from ..contracts.model.presentation import reported_label
from .model_evidence import ModelEvidence, CHECKS_ARTIFACT_TYPE, computed_result

MAX_EVIDENCE_ROWS = 128
_OMIT = {'residuals', 'rows', 'values', 'retained_positions', 'ordered_positions',
         'innovations', 'conditional_series', 'root_isolation', 'polynomials'}


_PROBABILITY_CHANGE_FIELDS = (
    "schema_version", "operation", "model_run_id", "model_id", "model_type", "nobs",
    "outcome", "outcome_label", "outcome_event_label", "variable", "variable_label", "delta", "increment",
    "scale", "estimate", "std_error", "covariance_estimator", "at",
    "ci_lower", "ci_upper", "level", "interval_method", "distribution", "df",
)


def probability_change_scalars(change):
    return {k: change[k] for k in _PROBABILITY_CHANGE_FIELDS if type(change.get(k)) in (str, int, float)}


def _selected_effect(products, ref, artifact, source, models, active_dependency=None):
    from ..postestimation.workflow_steps import completed_contrast, completed_effect
    from ..report_view_model import marginal_effect_table

    wrapper = artifact.payload
    owner, change = wrapper.get("source"), wrapper["result"]
    if (wrapper.get("schema_version") != "workbench.workflow.post-estimation/v1"
            or not isinstance(owner, dict) or artifact.inputs != (owner.get("artifact_id"),)
            or change.get("schema_version") != "workbench.postestimation.result/v1"
            or not all(isinstance(change.get(k), str) and change[k] for k in ("model_run_id", "model_id"))
            or owner.get("model_run_id") != change["model_run_id"] or owner.get("model_artifact_id") != change["model_id"]):
        raise WorkflowExecutionError("The selected effect lacks its recorded model or source binding.")
    key = (change["model_run_id"], change["model_id"])
    if models and key not in models:
        if active_dependency or change["operation"] == "margins":
            raise WorkflowExecutionError("The selected comparison belongs to a different fit.")
        return None
    model_ref = {"run_id": key[0], "artifact_id": key[1]}
    fit = products.load(model_ref)
    model = models.get(key)
    if not models:
        model = products.model(model_ref, fit)
        if not any(a.sha256 == source.sha256 for a in products.ancestors(model_ref)):
            model = None
    if change["operation"] == "margins":
        if not fit or not model or not completed_effect(products, ref, artifact, source.sha256, model, active_dependency):
            raise WorkflowExecutionError("The selected marginal effects differ from the fitted model or completed result receipt.")
        return marginal_effect_table(change, ref, {**model_ref, "sha256": fit.sha256})
    if (not model or model.get("model_id") != key[1]
            or not completed_contrast(products, ref, artifact, owner, change, {"sha256": source.sha256}, model, active_dependency)):
        raise WorkflowExecutionError("The selected probability change differs from its fitted model or completed result receipt.")
    return {**probability_change_scalars(change),
            "source_run_id": ref["run_id"], "source_artifact_id": ref["artifact_id"]}


def check_report_references(root, steps):
    """Check explicit identities only. Execution verifies contents, roles and ancestry."""
    from pathlib import Path
    from ..contracts.common.errors import OperationValidationError
    from .server_run_artifacts import bounded_context_index_ready, registered_records
    from ..refusals import refuse
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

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
            counts.update(key for entry in registered_records(run)
                          if isinstance(key := entry.get("artifact_id"), str) and key in selected)
        for key, field in selected.items():
            if counts[key] != 1:
                raise refuse(OperationValidationError,
                    f"{field}: select a uniquely registered run_id and artifact_id from completed results.",
                    field=field, decide="Select an existing result with an unambiguous registration.")


def collect_report_sources(root, target, refs, *, active_dependencies=None, structured_explorations=False):
    from ..postestimation.workflow_steps import REPORT_EFFECTS, OPERATION_PREFIX

    active_dependencies = active_dependencies or {}
    products = ModelEvidence(root)
    source = products.load(target)
    if source is None or source.artifact_type not in {'raw_data', 'processed_data', 'derived_data'}:
        raise WorkflowExecutionError('Report source is unavailable or changed.')
    result = {'references': [], 'models': [], 'diagnostic_rows': [], 'omitted_diagnostic_fields': 0}
    result['exploration_tables'] = []
    result['has_ar_certification'] = False
    evidence = []
    selected_models = {}
    header_keys = []
    changes = []

    def scalars(value, path='', depth=0):
        if isinstance(value, dict) and depth < 7:
            for key, item in value.items():
                if key not in _OMIT:
                    yield from scalars(item, path + '.' + str(key) if path else str(key), depth+1)
        elif isinstance(value, list) and path.rsplit('.', 1)[-1] in {
                'components', 'defined_components', 'undefined_points', 'root_brackets', 'checks', 'thresholds'}:
            result['omitted_diagnostic_fields'] += max(0, len(value)-32)
            for i, item in enumerate(value[:32]):
                yield from scalars(item, f'{path}[{i}]', depth+1)
        elif value is None or type(value) in {bool, int, float, str}:
            yield path, value

    for ref in refs:
        artifact = products.load(ref)
        if artifact is None and products.receipt_conflict(ref):
            raise WorkflowExecutionError("The selected result does not match its completed result receipt. "
                                         "Restore the original project or repeat the analysis before exporting.")
        if artifact is None or not any(a.sha256 == source.sha256 for a in products.ancestors(ref)):
            raise WorkflowExecutionError('A selected report result is unavailable, changed, or bound to another source.')
        if 'operation_record_id' in ref and (ref['sha256'] != artifact.sha256 or ref['artifact_type'] != artifact.artifact_type):
            raise WorkflowExecutionError('The report product differs from its approved receipt.')
        dependency = active_dependencies.get((ref["run_id"], ref["artifact_id"]))
        estimate = (artifact.payload or {}).get("result")
        is_effect = (artifact.artifact_type == "post_estimation" and isinstance(estimate, dict)
                     and OPERATION_PREFIX + str(estimate.get("operation")) in REPORT_EFFECTS)
        if dependency and (artifact.sha256 != dependency[3] or not is_effect or ref["role"] != "diagnostic"):
            raise WorkflowExecutionError("The selected comparison artifact differs from its receipt.")
        identity = {key: ref[key] for key in ['run_id', 'artifact_id', 'role']}
        identity.update({key: ref[key] for key in ('step_id', 'operation_record_id') if key in ref})
        result['references'].append({**identity, 'sha256': artifact.sha256})
        if ref['role'] in {'primary', 'sensitivity', 'model'}:
            model = products.model(ref, artifact)
            if model is None:
                raise WorkflowExecutionError('A report model reference is not a verified fitted model.')
            selected_models[(ref['run_id'], ref['artifact_id'])] = model
            from ..engine.capabilities import model_label

            label = reported_label(model) or model_label(model.get('model_type') or 'Fitted model')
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
            if artifact.artifact_type not in {'model_diagnostic', 'analysis_completion_evidence',
                    'lmm_analysis_evidence', 'post_estimation', 'p7_analysis', 'workflow_capability_result',
                    CHECKS_ARTIFACT_TYPE} and not computed_result(products, ref, artifact):
                raise WorkflowExecutionError('A diagnostic report reference is not registered diagnostic evidence.')
            payload = artifact.payload or {}
            if (artifact.artifact_type == "analysis_completion_evidence"
                    and not products.diagnostic(ref, artifact)):
                raise WorkflowExecutionError("The selected diagnostics differ from the registered model evidence.")
            values = payload.get('diagnostics', payload.get('result', payload))
            if structured_explorations and artifact.artifact_type == 'statistical_exploration' and (table := exploration_table(values, result['references'][-1])):
                result['exploration_tables'].append(table)
                continue
            if structured_explorations and (table := test_table(values, result['references'][-1])):
                result['exploration_tables'].append(table)
                continue
            if isinstance(values, dict) and isinstance(values.get('anderson_rubin_95'), dict):
                result['has_ar_certification'] |= 'global_certification' in values['anderson_rubin_95']
            if is_effect:
                changes.append((result["references"][-1], artifact, dependency))
                if estimate["operation"] == "discrete_change":
                    values = probability_change_scalars(estimate)
                elif structured_explorations:
                    continue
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
        change = _selected_effect(products, ref, artifact, source, selected_models, dependency)
        if change is not None and change.get("kind") == "margins":
            result["exploration_tables"].append(change)
        elif change is not None:
            result['observed_probability_changes'].append(change)
    shares = evidence_shares([len(rows) for rows in evidence], MAX_EVIDENCE_ROWS)
    for rows, share in zip(evidence, shares):
        result['diagnostic_rows'].extend(rows[:share])
        result['omitted_diagnostic_fields'] += len(rows) - share
    if not products.recheck_products():
        raise WorkflowExecutionError("The selected report evidence changed during verification.")
    return result


def evidence_shares(sizes, total):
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


def test_table(result, source):
    """Every comparison of a named statistical test, with the finding it states in words."""
    payload = result.get("result") if isinstance(result, dict) else None
    records = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(records, list) or not records or not all(
            isinstance(row, dict) and isinstance(row.get("test_id"), str) for row in records):
        return None
    columns, rows, notes = ["Test", "Variables", "N", "Effect", "Statistic", "p-value", "Adjusted p-value"], [], []
    findings = []
    grouped = any("group_column" in row for row in records)
    for row in records:
        variables = ", ".join(row["test_id"].split(":")[1:])
        group = [f"{row.get('group_column')} = {row.get('group')}"] if grouped else []
        effect = next((row[key] for key in ("effect", "effect_size") if isinstance(row.get(key), dict)), {})
        stated = isinstance(effect.get("conclusion"), str)
        sizes = None if stated else "; ".join(
            f"{name.replace('_', ' ')} {value:.6g}" for name, value in effect.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)) or None
        rows.append([str(row.get("test_type")).replace("_", " "), variables, *group, row.get("nobs"), sizes,
                     *(row.get(key) for key in ("statistic", "p_value", "p_value_corrected"))])
        if stated:
            findings.append(f"{variables}: {effect['conclusion']}.")
        notes.extend(str(warning) for warning in row.get("warnings") or [])
        if "method_version" in row:
            notes.append(f"Method version {row['method_version']}.")
        notes.extend(str(item) for item in row.get("assumptions") or [])
    if grouped:
        columns.insert(2, "Group")
    effect_column = columns.index("Effect")
    if all(row[effect_column] is None for row in rows):
        columns.pop(effect_column)
        rows = [row[:effect_column] + row[effect_column + 1:] for row in rows]
    return {"kind": "tests", "title": str(result.get("operation_id", "")).removeprefix("test.").replace("_", " ").capitalize(),
            "source": source, "columns": columns, "rows": rows, "notes": list(dict.fromkeys(findings + notes))}


def exploration_table(result, source):
    if not isinstance(result, dict):
        return None
    operation = result.get("operation")
    if operation not in {"summarize", "tabulate"}:
        return None
    group_by = result.get("group_by")
    grouped = group_by is not None
    if grouped and not isinstance(group_by, str):
        return None
    groups = result.get("groups") if grouped else [result]
    if not isinstance(groups, list) or not groups:
        return None
    columns = (["Variable", "N", "Mean", "SD", "Min", "Max"] if operation == "summarize"
               else ["Variable", "Value", "Frequency", "Percent", "Valid percent"])
    if grouped:
        columns.insert(0, group_by if group_by not in columns else f"Group ({group_by})")
    notes, rows = [], []
    for item in result.get("filters") or []:
        if not isinstance(item, dict) or not {"column", "operator", "value"} <= item.keys():
            return None
        notes.append(f"Filter: {item['column']} {item['operator']} {item['value']}")
    if result.get("empty_group_values"):
        notes.append("Groups with no matching observations: " + ", ".join(map(str, result["empty_group_values"])))
    for group in groups:
        if not isinstance(group, dict) or grouped and "value" not in group:
            return None
        variables = group.get("variables")
        if not isinstance(variables, dict):
            return None
        group_key = [group["value"]] if grouped else []
        if operation == "summarize":
            for variable, stats in variables.items():
                fields = ("obs", "mean", "std_dev", "min", "max")
                if not isinstance(stats, dict) or not all(key in stats for key in fields):
                    return None
                rows.append([*group_key, variable, *(stats[key] for key in fields)])
            skipped = group.get("non_numeric_columns")
            if skipped:
                notes.append("Non-numeric columns excluded: " + ", ".join(skipped))
        else:
            fields = ("variable", "value", "count", "percent", "valid_percent")
            for entry in group.get("rows", []):
                if not isinstance(entry, dict) or not all(key in entry for key in fields):
                    return None
                rows.append([*group_key, *(entry[key] for key in fields)])
            if group.get("frequency_weight"):
                notes.append(f"Frequencies use the count weights in {group['frequency_weight']}.")
            for variable, stats in variables.items():
                if not isinstance(stats, dict):
                    return None
                if stats.get("truncated") and "distinct" in stats:
                    scope = f" ({group_by} = {group['value']})" if grouped else ""
                    notes.append(f"The registered frequencies for {variable}{scope} omit some of its {stats['distinct']} distinct values.")
    if not rows:
        return None
    title = "Summary" if operation == "summarize" else "Frequencies"
    return {"title": f"{title} by {group_by}" if grouped else title, "source": source,
            "columns": columns, "rows": rows, "notes": list(dict.fromkeys(notes))}
