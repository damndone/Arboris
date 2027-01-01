"""Registered model, diagnostic and computed-result bindings for all research clients."""
from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..canonical import sha256_canonical
from ..contracts.model.arma_garch import ARMA_GARCH_PACK_ID
from ..contracts.model.linear_mixed_effects import LMM_MODEL_TYPE
from .effect_evidence import effect_diagnostics, effect_owner
from .research_history import ResearchProducts
from .calculation_outcome import without_estimate

NATIVE_COMPANIONS = {
    "iv_2sls": ({"iv_diagnostics": "iv"}, ("point_definition",)),
    "did": ({"did_diagnostics": "did"}, ()),
    "panel_ols": ({}, ()),
    "survival_cox": ({"survival_evidence": None}, ()),
}
CHECKS_ARTIFACT_TYPE = "model_checks"


def registered_model_completion_ref(run_root: Path, result: dict[str, Any]) -> dict[str, str] | None:
    """Identify the unique model slot. Certification still verifies the artifact and its lineage."""
    from .results_service import ModelEvidence as LoadedModel

    if isinstance(result, LoadedModel):
        if result.owner != (run_root, result.get("model_id")) or not result.registered_sha256:
            return None
        return {"run_id": run_root.name, "artifact_id": result["model_id"],
                "registered_sha256": result.registered_sha256, "binding_status": "registered"}
    from .pinned_run_directory import PinnedRunError
    from .server_run_artifacts import RegisteredRunArtifacts

    try:
        return RegisteredRunArtifacts(run_root).model_registration(result.get("model_id"))
    except (OSError, ValueError, TypeError, RecursionError, PinnedRunError):
        return None


def model_evidence_ref(run_root: Path | None, result: dict[str, Any], *, run_id: str) -> dict[str, Any]:
    """Keep legacy numeric aliases separate from usable completion bindings."""
    model_id = result['model_id']
    value = {'run_id': run_id, 'model_id': model_id, 'result_ref': f'model_results:{model_id}'}
    ref = registered_model_completion_ref(run_root, result) if run_root is not None and run_root.name == run_id else None
    if ref is not None:
        value.update(artifact_id=ref['artifact_id'], registered_sha256=ref['registered_sha256'],
                     binding_status='registered',
                     completion_ref={'run_id': ref['run_id'], 'artifact_id': ref['artifact_id']})
    return value


def _model_refs(table):
    if isinstance(table, Mapping) and isinstance(table.get("models"), list):
        for model in table["models"]:
            if isinstance(model, Mapping):
                ref = model.get("evidence_ref")
                nested = ref.get("completion_ref") if isinstance(ref, Mapping) else None
                yield [item for item in (model, ref, nested) if isinstance(item, Mapping)]


def model_runs(table):
    return (item.get("run_id") for refs in _model_refs(table) for item in refs)


def _run_ids(values):
    return isinstance(values, (list, tuple)) and all(isinstance(r, str) and r for r in values)


def _dataset_owners(output, runs):
    groups = output.get("dataset_counts")
    if groups is None:
        return True
    unknown = output.get("unknown_dataset_runs", ())
    if not isinstance(groups, list) or not _run_ids(unknown):
        return False
    owners = list(unknown)
    for group in groups:
        if not isinstance(group, Mapping) or not _run_ids(group.get("run_ids")):
            return False
        owners.extend(group["run_ids"])
    return len(owners) == len(set(owners)) and (runs is None or set(owners) == set(runs))


def _coordinates(refs):
    coordinates = {}
    for item in refs:
        for key in ("run_id", "model_id", "artifact_id"):
            value = item.get(key)
            if value is not None and (not isinstance(value, str) or not value or coordinates.setdefault(key, value) != value):
                return None
        if any(item.get(key) is not None and not isinstance(item[key], Mapping) for key in ("completion_ref", "evidence_ref")):
            return None
    return coordinates


def conflicting_model_sources(output, branches=None, *, owner=None):
    """Refuse contradictory result coordinates without upgrading an unregistered legacy reference."""
    if not isinstance(output, Mapping) or not isinstance(output.get("models"), list):
        return False
    runs = output.get("run_ids")
    if (runs is not None and not _run_ids(runs)) or not _dataset_owners(output, runs):
        return True
    selected = [b for b in branches if isinstance(b, Mapping)] if isinstance(branches, list) else []
    files = {}
    for refs in _model_refs(output):
        if "coefficients" not in refs[0]:
            continue
        coordinates = _coordinates(refs)
        if coordinates is None:
            return True
        run = coordinates.get("run_id", owner)
        if owner and run != owner:
            return True
        if runs is not None:
            if run is None and len(runs) == 1:
                run = runs[0]
            if run not in runs:
                return True
        if selected and not any(all(b.get(k, v) == v for k, v in coordinates.items()) for b in selected):
            return True
        model, artifact = coordinates.get("model_id"), coordinates.get("artifact_id")
        if run and model and artifact and files.setdefault((run, model), artifact) != artifact:
            return True
    return False


def registered_fit_artifact(model, run_id, model_id):
    ref = model.get("evidence_ref")
    if (model.get("run_id") == run_id and model.get("model_id") == model_id
            and isinstance(ref, dict) and ref.get("binding_status") == "registered"
            and model.get("artifact_id", ref.get("artifact_id")) == ref.get("artifact_id")
            and ref.get("run_id") == run_id and ref.get("model_id") == model_id
            and isinstance(ref.get("artifact_id"), str) and ref["artifact_id"]
            and ref.get("completion_ref") == {"run_id": run_id, "artifact_id": ref["artifact_id"]}):
        return ref["artifact_id"]
    return None


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def primary_result_artifact(family) -> str:
    primary = family.expected_artifacts[0]
    return next((key for key, kind in family.published_artifacts
                 if kind == "model_result_packet" and key.startswith(primary + ".")), primary)


def matches_result(family, result):
    """Resolve stored aliases and check the variant when families share a packet type."""
    from ..combinators.by_group import capability_for
    from ..contracts.model.result_envelope_registry import declaration_for
    from ..contracts.model.presentation import result_presentation

    kind = result.get("model_type")
    if not isinstance(kind, str) or result.get("kernel_family", family.family) != family.family:
        return False
    name, _, variant = family.family.partition(":")
    if variant:
        field = result_presentation(name).diagnostic_family_field
        if kind not in (name, family.family) or field and field in result and result[field] != variant:
            return False
        if kind == family.family or field and field in result or "kernel_family" in result:
            return True
    declaration = declaration_for(kind)
    return family.family in (capability_for(kind), declaration.family if declaration else kind)


def grouped_model_members(collection, inputs, spec):
    """Resolve the registered models, never a free-form result path from a collection."""
    from ..contracts.model.result_collection import ResultCollectionError, validate_result_collection

    validate_result_collection(collection)
    estimated = [member for member in collection["members"] if member["status"] == "estimated"]
    parameters = collection["parameters"]
    if (collection["combinator"] != "by_group" or collection["capability"] != spec["model_family"]
            or parameters.get("column") != spec.get("by_group")
            or parameters.get("n_groups") != len(collection["members"])
            or not estimated or len(estimated) != len(inputs) or len(set(inputs)) != len(inputs)):
        raise ResultCollectionError("By-group estimates do not match the registered models and grouping column.")
    owners = {f"model_results/{model}.json": model for model in inputs}
    if set(owners) != {member["result_ref"] for member in estimated}:
        raise ResultCollectionError("A by-group member names a different result.")
    return {owners[member["result_ref"]]: member["key"] for member in estimated}


def has_coefficient_interval(result):
    """Require both bounds on the same coefficient. Withheld inference may have null endpoints."""
    coefficients = result.get("coefficients")
    if not isinstance(coefficients, Mapping):
        return False
    for row in coefficients.values():
        if not isinstance(row, Mapping):
            continue
        if "ci_lower" in row and "ci_upper" in row:
            bounds = (row["ci_lower"], row["ci_upper"])
        else:
            bounds = row.get("confidence_interval")
        if (isinstance(bounds, (list, tuple)) and len(bounds) == 2
                and all(bound is None or type(bound) in (int, float) for bound in bounds)):
            return True
    return False


_BOUND_PAIRS = (("ci_lower", "ci_upper"), ("ci_low", "ci_high"), ("conf_low", "conf_high"), ("lower", "upper"))
_INTERVALS = frozenset({"confidence_interval", "confidence_intervals", "conf_int"})


def reports_interval(result):
    """Whether a stored result states a confidence interval with at least one finite bound."""
    pending = [(result, False)]
    while pending:
        value, named = pending.pop()
        if isinstance(value, Mapping):
            pairs = _BOUND_PAIRS if named else _BOUND_PAIRS[:-1]
            if any(low in value and high in value and (finite_number(value[low]) or finite_number(value[high]))
                   for low, high in pairs):
                return True
            pending.extend((item, named or key in _INTERVALS) for key, item in value.items()
                           if isinstance(item, (Mapping, list, tuple)))
        elif named and len(value) == 2 and any(finite_number(bound) for bound in value):
            return True
        else:
            pending.extend((item, named) for item in value if isinstance(item, (Mapping, list, tuple)))
    return False


def fitted_model(artifact):
    if artifact is None or artifact.artifact_type not in {'model_result', 'workflow_result', 'model_result_packet'}:
        return None
    value = artifact.payload or {}
    for _ in range(3):
        if isinstance(value.get('result'), dict):
            value = value['result']
        elif isinstance(value.get('payload'), dict):
            value = value['payload']
        else:
            break
    if value.get('model_type') == LMM_MODEL_TYPE and artifact.artifact_type != 'model_result_packet':
        return None
    if value.get('status') in {'failed', 'unavailable', 'not_applicable'} or value.get('converged') is False:
        return None
    if value.get('fit_scope') == 'training_only':
        return None
    coefficients = value.get('coefficients')
    if not isinstance(value.get('model_id'), str) or not value['model_id']:
        return None
    if (not finite_number(value.get('nobs')) or value['nobs'] <= 0 or not isinstance(coefficients, dict)
            or not any(isinstance(row, dict) and finite_number(row.get('estimate'))
                       and finite_number(row.get('std_error')) and row['std_error'] >= 0 for row in coefficients.values())):
        return None
    if value.get('point_estimation_fingerprint') is None:
        value = {**value, 'point_estimation_fingerprint': sha256_canonical({'point_estimates': {
            name: row['estimate'] for name, row in coefficients.items() if isinstance(row, dict) and finite_number(row.get('estimate'))}})}
    return value


def matches_completion(model_id, model, record):
    return (isinstance(model, dict) and isinstance(record, dict)
            and record.get('contract') in ('analysis-completion.evidence.v1', 'analysis-completion.evidence.v2')
            and record.get('status') == 'complete'
            and model.get('model_id') == model_id == record.get('model_id')
            and isinstance(model.get('model_type'), str) and record.get('model_type') == model['model_type']
            and record.get('model_payload_sha256') == sha256_canonical(model))


def completed_fit(run_root, model_id):
    """Read the current fit, sample and role metadata under a single completed index generation."""
    from .server_run_artifacts import RegisteredRunArtifacts, completed_products

    owner = RegisteredRunArtifacts(run_root)
    owner.completed_records()
    if not owner.model_registration(model_id):
        raise ValueError("The selected model has no unique registration.")
    fit = {}
    for name, (key, path, kind) in completed_products(model_id).items():
        product = owner.verified(key, expected_path=path)
        if not product or product.artifact_type != kind or not isinstance(product.payload, dict):
            raise ValueError(f"The registered {name} does not belong to this fit.")
        fit[name] = product
    model, record = fit["model"].payload, fit["completion"].payload
    if (not matches_completion(model_id, model, record) or record["contract"] != "analysis-completion.evidence.v2"
            or model.get("nobs") != record.get("nobs") or model_id not in fit["completion"].inputs):
        raise ValueError("The completed result does not match the selected fit.")
    if (record["model_type"] not in NATIVE_COMPANIONS or not isinstance(record.get("source"), dict)
            or not verified_diagnostics(fit["completion"], owner.verified)):
        raise ValueError("The completion evidence does not match the registered diagnostics.")
    return fit


def verified_diagnostics(companion, load):
    value = companion.payload
    required = NATIVE_COMPANIONS[value['model_type']][0]
    if (not {value['model_id'], (value.get('source') or {}).get('artifact_id'), *required}.issubset(companion.inputs)
            or value.get('diagnostic_artifact_ids') != list(required)
            or not isinstance(hashes := value.get('diagnostic_artifact_sha256', {}), dict)
            or hashes.keys() != required.keys() or not isinstance(value.get('diagnostics'), dict)
            or not isinstance(value.get('point_estimation_fingerprint'), str)):
        return False
    for artifact_id, family in required.items():
        diagnostic = load(artifact_id)
        if diagnostic is None or diagnostic.sha256 != hashes[artifact_id]:
            return False
        if family:
            if diagnostic.artifact_type != 'model_diagnostic' or not diagnostic.payload:
                return False
            original = diagnostic.payload
            if value['contract'] == 'analysis-completion.evidence.v2':
                from .completion_products import diagnostic_summary

                original = diagnostic_summary(original)
            if sha256_canonical(original) != sha256_canonical(value['diagnostics'].get(family)):
                return False
    return True


def companion_model(products, ref, artifact, model):
    if not isinstance(model.get('model_type'), str):
        return None
    if model['model_type'] not in NATIVE_COMPANIONS:
        return model
    model_id = model['model_id']
    registration = products.model_registration(ref['run_id'], model_id)
    if (model_id != ref['artifact_id'] or artifact.artifact_id != model_id
            or not registration or registration['registered_sha256'] != artifact.sha256):
        return None
    companion = products.load({'run_id': ref['run_id'], 'artifact_id': model['model_id'] + '.completion'})
    if companion is None or companion.artifact_type != 'analysis_completion_evidence':
        return None
    value = companion.payload or {}
    if (not matches_completion(model_id, artifact.payload, value)
            or value.get('model_type') != model['model_type'] or value.get('nobs') != model['nobs']):
        return None
    source = value.get('source')
    if (not isinstance(source, dict) or not isinstance(source.get('artifact_id'), str)
            or type(source.get('row_count')) is not int
            or source['row_count'] < model['nobs']):
        return None
    registered = products.load({'run_id': ref['run_id'], 'artifact_id': source.get('artifact_id')})
    if registered is None or registered.sha256 != source.get('sha256'):
        return None
    if value['contract'] == 'analysis-completion.evidence.v1':
        positions = value.get('retained_positions')
        if (not isinstance(positions, list) or len(positions) != model['nobs']
                or any(type(p) is not int or p < 0 or p >= source['row_count'] for p in positions)
                or positions != sorted(set(positions))
                or sha256_canonical(positions) != value.get('analysis_sample_fingerprint')):
            return None
    else:
        sample = value.get('sample') or {}
        if (not isinstance(sample, dict) or sample.get('retained_count') != model['nobs']
                or sample.get('missing_count') != source['row_count']-model['nobs']
                or sample.get('fingerprint_version') != 'numpy-bytes.v1'
                or sample.get('positions_sha256') != value.get('analysis_sample_fingerprint')
                or len(str(sample.get('positions_sha256', ''))) != 64):
            return None
    if not verified_diagnostics(companion, lambda key: products.load({"run_id": ref["run_id"], "artifact_id": key})):
        return None
    fields = NATIVE_COMPANIONS[model['model_type']][1]
    products.native_diagnostics[ref['run_id'], companion.artifact_id] = value
    return {**model, **{key: value.get(key) for key in fields},
            'point_estimation_fingerprint': value['point_estimation_fingerprint'],
            'analysis_sample_fingerprint': value['analysis_sample_fingerprint']}


def computed_result(products, ref, artifact):
    """A registered result that holds an estimate; a saved refusal is evidence of the refusal alone."""
    return registered_result(products, ref, artifact) and not without_estimate(artifact.payload.get('result'))


def registered_result(products, ref, artifact):
    """The artifact reader verifies bytes/lineage; this checks the product kind."""
    if artifact is None or not artifact.payload:
        return False
    value = artifact.payload
    if artifact.artifact_type in {'model_result', 'workflow_result', 'model_result_packet'}:
        return products.model(ref, artifact) is not None
    if artifact.artifact_type == 'statistical_exploration':
        result = value.get('result')
        return (value.get('schema_version') == 'statistical-exploration.v1'
                and isinstance(result, dict) and bool(result) and not value.get('error')
                and not result.get('error') and result.get('status') in {None, 'completed'})
    if artifact.artifact_type == 'workflow_capability_result':
        result = value.get('result')
        return (value.get('schema_version') == 'workbench.workflow.capability/v1'
                and isinstance(result, dict) and bool(result) and not result.get('error')
                and result.get('status') in {None, 'completed'})
    if artifact.artifact_type == 'p7_analysis':
        result = value.get('result')
        return (value.get('schema_version') == 'workbench.workflow.p7-pack/v1'
                and isinstance(result, dict) and result.get('status') == 'completed'
                and bool(result.get('result')) and not result.get('error'))
    if artifact.artifact_type == 'post_estimation':
        result = value.get('result')
        return (value.get('schema_version') == 'workbench.workflow.post-estimation/v1'
                and isinstance(result, dict) and result.get('schema_version') == 'workbench.postestimation.result/v1'
                and not result.get('error'))
    if artifact.artifact_type == 'statistical_test':
        result = value.get('result')
        return (value.get('payload_schema') == 'workbench.statistical_tests.named-family'
                and isinstance(result, dict) and bool(result.get('results')) and not result.get('error'))
    return False


class ModelEvidence(ResearchProducts):
    """Keep per-review state tied to the verified generation of each artifact."""

    def __init__(self, project_root):
        super().__init__(project_root)
        self.native_models = {}
        self.native_diagnostics = {}

    def model(self, ref, artifact):
        if artifact is not None and (artifact.artifact_type in {'p7_analysis', 'workflow_capability_result'}
                or (artifact.payload or {}).get('model_type') == ARMA_GARCH_PACK_ID):
            key = (ref['run_id'], ref['artifact_id'])
            if key not in self.native_models:
                from .time_series_result_adapter import read_arima_completion, read_garch_completion

                reader = read_arima_completion if artifact.artifact_type == 'p7_analysis' else read_garch_completion
                projected = reader(self.runs / ref['run_id'], artifact)
                self.native_models[key] = projected[0] if projected else None
                if projected:
                    self.native_diagnostics[key] = projected[1]
            return self.native_models[key]
        model = fitted_model(artifact)
        return companion_model(self, ref, artifact, model) if model is not None else None

    def diagnostic(self, ref, artifact):
        if not artifact:
            return None
        key = ref['run_id'], ref['artifact_id']
        if artifact.artifact_type == 'model_diagnostic' and (model_id := effect_owner(artifact.artifact_id)):
            owner = {'run_id': key[0], 'artifact_id': model_id}
            model = self.model(owner, self.load(owner))
            return effect_diagnostics(artifact.payload, model) if model is not None else None
        if artifact.artifact_type != 'analysis_completion_evidence':
            return self.native_diagnostics.get(key, artifact.payload)
        if key not in self.native_diagnostics:
            model_id = (artifact.payload or {}).get('model_id')
            if not isinstance(model_id, str) or key[1] != model_id + '.completion':
                return None
            owner = {'run_id': key[0], 'artifact_id': model_id}
            self.model(owner, self.load(owner))
        if self.native_diagnostics.get(key) is artifact.payload and key[0] not in self.changed_runs:
            return artifact.payload
        return None


def factorial_estimates(result, coefficients):
    """Project fitted means and both directions of conditional change from a registered full design."""
    from ..contracts.model.ols import factorial_binding
    from .results_service import ModelEvidence as RegisteredModel

    design = result.get("factorial_design")
    if (not isinstance(design, dict) or not isinstance(result, RegisteredModel) or not result.registered_sha256
            or result.owner[1] != result.get("model_id") or result.get("intercept") is not True
            or result.get("weights") is not None or result.get("multiple_imputation") or result.get("by_group")):
        return None
    try:
        product = design["product"]
        columns = result["x_columns"]
        a, b = [name for name in columns if name != product]
        if (len(columns) != 3 or len({a, b, product, "Intercept"}) != 4 or len(coefficients) != 4
                or design["binding"] != factorial_binding(result, product)):
            return None
        estimates = {row["term"]: row["estimate"] for row in coefficients}
        if (set(estimates) != {"Intercept", a, b, product} or not all(map(finite_number, estimates.values()))
                or any(result["coefficients"][k]["estimate"] != v for k, v in estimates.items())):
            return None
        base, x, y, xy = (estimates[k] for k in ("Intercept", a, b, product))
        means = [base, base + y, base + x, math.fsum([base, x, y, xy])]
        changes = [y, y + xy, x, x + xy]
        if not all(map(finite_number, [*means, *changes])):
            return None
        return {"factors": [a, b], "product": product, "mean_order": ["00", "01", "10", "11"],
                "means": means, "change_order": ["01-00", "11-10", "10-00", "11-01"], "changes": changes,
                "sample_fingerprint": result["analysis_sample_fingerprint"]}
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
