"""Model-results reading + issue-stream normalization.

Reads the ``model_results/*.json`` a run produced and reconciles the stored
guardrail issues with the final preprocessing state (e.g. surfacing
auto-dummy-coding as an INFO issue). Pure functions over a run directory and
plain dicts — no HTTP, no filesystem writes.

Extracted verbatim from ``api.py`` in v1.6.10 (D1 decomposition, Phase 2).
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path

from ..contracts.model.result_versions import VERSIONS_KEY, ResultVersions, method_facts
from ..domain import GuardrailIssue, Severity
from ..estimation_engine import engine_provenance
from ..research_contracts import same_request
from ..term_parser import is_q_quoted_dummy, parse_term
from .effect_evidence import recorded_design
from .lmm_result_adapter import VersionedResultReadError, read_lmm_public_results
from .pinned_run_directory import PinnedRunError
from .saved_fit_review import review_saved_fits
from .server_run_artifacts import matches_step_receipt, read_completion_dataset_source, read_model_sources, read_saved_run_inputs
from .research_history import ResearchProducts, registered_workflow_source


_OLS_RESULT_CONTRACT_RE = re.compile(r"^ols_result_contract_v(\d+)$")


def validate_result_contract(result: Mapping[str, object]) -> dict[str, object]:
    """Read and validate the additive OLS contract without label inference."""
    if not isinstance(result, Mapping):
        raise ValueError("SOURCE_CONTRACT_UNSUPPORTED: result must be an object")
    version = result.get("contract_version")
    match = _OLS_RESULT_CONTRACT_RE.fullmatch(version) if isinstance(version, str) else None
    if match is None or int(match.group(1)) < 1:
        raise ValueError("SOURCE_CONTRACT_UNSUPPORTED: missing or unsupported OLS contract")
    if result.get("model") != "ols" or result.get("model_type") not in {
        "ols",
        "ols_robust",
        "ols_clustered",
        "ols_hac",
    }:
        raise ValueError("SOURCE_CONTRACT_UNSUPPORTED: result is not an OLS result")
    stable_ids = result.get("stable_result_ids")
    candidates = result.get("candidate_result_ids")
    coefficients = result.get("coefficients")
    if (
        not isinstance(stable_ids, list)
        or not stable_ids
        or any(not isinstance(item, str) or not item for item in stable_ids)
        or len(set(stable_ids)) != len(stable_ids)
        or candidates != stable_ids
        or not isinstance(coefficients, Mapping)
    ):
        raise ValueError("SOURCE_CONTRACT_UNSUPPORTED: unstable OLS result IDs")
    coefficient_ids = {
        coefficient.get("result_id")
        for coefficient in coefficients.values()
        if isinstance(coefficient, Mapping)
    }
    if coefficient_ids != set(stable_ids):
        raise ValueError("SOURCE_CONTRACT_UNSUPPORTED: coefficient IDs do not match result IDs")
    return dict(result)


def read_coefficient_by_result_id(
    result: Mapping[str, object], result_id: str
) -> dict[str, object] | None:
    """Resolve an OLS coefficient by its stored stable ID, never by display label."""
    validated = validate_result_contract(result)
    coefficients = validated["coefficients"]
    if not isinstance(coefficients, Mapping) or not isinstance(result_id, str):
        return None
    for coefficient in coefficients.values():
        if isinstance(coefficient, Mapping) and coefficient.get("result_id") == result_id:
            return dict(coefficient)
    return None


class ModelEvidence(dict):
    """A bounded model plus its issuing source. The identity is never a field of the result."""

    __slots__ = ("owner", "registered_sha256")

    def __init__(self, result, run_root, digest):
        super().__init__(result)
        self.owner = (run_root, result["model_id"])
        self.registered_sha256 = digest


def read_model_results(run_root: Path) -> list[dict]:
    """Inspect historical files, including pre-version migrations, without issuing evidence."""
    return _models(run_root, include_sample_rows=True, for_evidence=False)


def read_verified_model_results(run_root: Path, *, include_sample_rows: bool = True) -> list[dict]:
    """Verify indexed files for presentation, reuse and calculation. Unindexed models receive no binding."""
    return _models(run_root, include_sample_rows=include_sample_rows, for_evidence=True)


def _models(run_root, *, include_sample_rows, for_evidence):
    try:
        sources, versioned = read_model_sources(run_root, include_sample_rows=include_sample_rows, for_evidence=for_evidence)
    except (PinnedRunError, OSError, ValueError, RecursionError) as exc:
        code = exc.code if isinstance(exc, PinnedRunError) else "MODEL_RESULT_SOURCE_INVALID"
        raise VersionedResultReadError(code, None) from None
    results = [data if include_sample_rows else ModelEvidence(data, run_root, digest) for data, digest in sources]
    inputs = read_saved_run_inputs(run_root) if results else {}
    companion = {}
    if any(VERSIONS_KEY not in result for result in results):
        if inputs is None:
            raise ValueError("RESULT_VERSIONS_INVALID: the saved request is unreadable.")
        companion = inputs.get(VERSIONS_KEY, {})
        if not isinstance(companion, dict):
            raise ValueError("RESULT_VERSIONS_INVALID: model receipts must be an object.")
    for result in results:
        versions = result.get(VERSIONS_KEY, companion.get(result.get("model_id")))
        if versions is not None:
            result.update(ResultVersions.for_result(versions, result).as_dict())
        result.update(method_facts(result))
        result.update(recorded_design(run_root, result))
    review_saved_fits(run_root, results, inputs)
    if versioned:
        packets = read_lmm_public_results(run_root)
        ids = {result["model_id"] for result in results}
        if any(packet["model_id"] in ids for packet in packets):
            raise VersionedResultReadError("MODEL_RESULT_ID_AMBIGUOUS", None)
        results.extend(packets)
    return results


def registered_fit_settings(run_root: Path, model_ids):
    """Read only requested model receipts from one generation of the index."""
    from ..report_view_model import fit_settings
    from .server_run_artifacts import RegisteredRunArtifacts

    try:
        index = RegisteredRunArtifacts(run_root)
    except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
        return {}
    result = {}
    for key in model_ids:
        try:
            if not index.model_registration(key):
                continue
            artifact = index.verified(key)
            if (artifact and artifact.artifact_type in {"model_result", "model_result_packet"}
                    and artifact.payload and artifact.payload.get("model_id") == key
                    and artifact.payload.get("run_id", run_root.name) == run_root.name):
                result[key] = artifact.sha256, fit_settings(artifact.payload)
        except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
            continue
    try:
        return result if index.current() else {}
    except OSError:
        return {}


def read_model_coefficient_view(run_root: Path, results: list[dict]) -> dict | None:
    """Use a family-owned read-time projection without changing its packet."""
    from ..contracts.model.presentation import result_presentation

    for result in results:
        reader = result_presentation(result.get("model_type", "")).coefficient_view
        if reader is not None:
            view = reader(run_root, result.get("model_id"))
            if view is not None:
                return view
    return None


def _model_results(run_root: Path) -> list[dict]:
    """Compatibility wrapper for the existing HTTP route import."""

    results = read_verified_model_results(run_root)
    # Keep the existing full selection available to API readers. UI/context
    # consumers use the additive bounded receipt, only for opted-in results.
    return [
        {**result, "engine_provenance": provenance} if (provenance := engine_provenance(result)) is not None else result
        for result in results
    ]


def _normalize_issue_stream(errors: dict, model_results: list[dict]) -> dict:
    """Align legacy/stored issues with the final model preprocessing state."""
    issues = errors.get("issues", [])
    if not isinstance(issues, list):
        return {"issues": []}
    dummy_coded = _dummy_coded_columns(model_results)
    if not dummy_coded:
        return {"issues": issues}

    normalized: list[dict] = []
    emitted_auto: set[str] = set()
    for issue in issues:
        if not isinstance(issue, dict):
            normalized.append(issue)
            continue
        evidence = issue.get("evidence", {})
        column = evidence.get("column") if isinstance(evidence, dict) else None
        if issue.get("code") == "CATEGORICAL_CANDIDATE" and column in dummy_coded:
            if column not in emitted_auto:
                normalized.append(_auto_dummy_coded_issue(column))
                emitted_auto.add(column)
            continue
        normalized.append(issue)

    existing_auto = {
        issue.get("evidence", {}).get("column")
        for issue in normalized
        if isinstance(issue, dict)
        and issue.get("code") == "CATEGORICAL_AUTO_DUMMY_CODED"
        and isinstance(issue.get("evidence"), dict)
    }
    for column in sorted(dummy_coded - existing_auto - emitted_auto):
        normalized.append(_auto_dummy_coded_issue(column))
    return {"issues": normalized}


def _dummy_coded_columns(model_results: list[dict]) -> set[str]:
    columns: set[str] = set()
    for result in model_results:
        coefficients = result.get("coefficients", {})
        if not isinstance(coefficients, dict):
            continue
        for term in coefficients:
            if not isinstance(term, str):
                continue
            if is_q_quoted_dummy(term):
                columns.add(parse_term(term).source_id)
    return columns


def _auto_dummy_coded_issue(column: str) -> dict:
    return GuardrailIssue(
        Severity.INFO,
        "CATEGORICAL_AUTO_DUMMY_CODED",
        f"Column '{column}' was detected as categorical and automatically dummy-coded.",
        evidence={"column": column, "preprocessing": "dummy_coded"},
        affected_stage="data_cleaning",
        variables=[column],
        template_key="categorical_auto_dummy",
    ).to_dict()


def _numeric(value):
    return type(value) in (float, int) and math.isfinite(value)


def valid_marginal_effects(spec, result):
    """Require a complete effect row for every requested term on the declared scale."""
    effects = result.get("effects")
    variables = spec.get("variables")
    level = result.get("level")
    distribution, df = result.get("distribution"), result.get("df")
    if (not isinstance(effects, list) or not effects or not isinstance(variables, list)
            or len(variables) != len(effects) or not all(isinstance(v, str) and v for v in variables)
            or len(set(variables)) != len(variables)
            or result.get("at") not in ("average", "means") or result["at"] != spec.get("at", "average")
            or result.get("scale") != "response" or not _numeric(level) or not 0 < level < 1
            or level != spec.get("level", 0.95) or distribution not in ("t", "z")
            or (distribution == "t" and (not _numeric(df) or df <= 0)) or (distribution == "z" and df is not None)):
        return False
    for field, row in zip(variables, effects):
        if not isinstance(row, dict) or row.get("variable") != field:
            return False
        interval = row.get("ci")
        if (not _numeric(row.get("estimate")) or not _numeric(row.get("std_error")) or row["std_error"] < 0
                or not isinstance(interval, list) or len(interval) != 2 or not all(map(_numeric, interval))
                or not interval[0] <= row["estimate"] <= interval[1]):
            return False
        if row["std_error"] == 0 and row.get("statistic") is None and row.get("p_value") is None:
            if "log_p_value" in row or "p_value_display" in row:
                return False
            continue
        if not _numeric(row.get("statistic")):
            return False
        if "log_p_value" in row or "p_value_display" in row:
            from ..contracts.model.presentation import tail_fields
            from ..contracts.model.result_versions import CURRENT_FIT_POLICY
            from ..econometrics.normalize import log_tail

            policy, tail = row.get("fit_policy_version"), tail_fields(row)
            if (not row["std_error"] or not row["statistic"] or type(policy) is not int or not 7 <= policy <= CURRENT_FIT_POLICY
                    or row["statistic"] != row["estimate"]/row["std_error"]
                    or not tail or row.get("p_value_display") != tail["p_value_display"]
                    or row["log_p_value"] != log_tail(abs(row["statistic"]), df)):
                return False
        elif not _numeric(row.get("p_value")) or not 0 <= row["p_value"] <= 1:
            return False
    return True


def _cells(registry, source, design, states):
    cells, refs = [], []
    for period in ("pre", "post"):
        state = states[period]
        ref = {"run_id": source["run_id"], "artifact_id": f"statistical_exploration_{str(state['result_fingerprint'])[:24]}"}
        artifact = registry.small_json(ref, "statistical_exploration")
        if (ref["artifact_id"] not in state["artifact_ids"] or not artifact or
                artifact.artifact_type != "statistical_exploration"):
            return None
        data = artifact.payload
        spec, result = data["spec"], data["result"]
        if (data["fingerprint"] != state["result_fingerprint"] or spec["operation"] != "summarize"
                or data["source_sha256"] != source["sha256"] or data["source_artifact_id"] != source["artifact_id"]
                or spec["selected_columns"] != [design["outcome"]]
                or spec["filters"] != [{"column": design["period"], "operator": "eq", "value": design[period]}]
                or spec["options"] != {"group_by": design["group"], "group_values": [design["control"], design["treated"]]}
                or len(result["groups"]) != 2):
            return None
        groups = {group["value"]: group["variables"][design["outcome"]] for group in result["groups"]}
        for role in ("control", "treated"):
            value = groups[design[role]]
            if not _numeric(value["mean"]) or type(value["obs"]) is not int or value["obs"] <= 0:
                return None
            cells.append({"period": period, "group": role, "mean": value["mean"], "n": value["obs"]})
        refs.append({**ref, "sha256": artifact.sha256})
    return cells, refs


def _branch_model(registry, source, record, step, state, outcome, predictors, *, derived=None):
    from ..contracts.model.execution_profile import source_eligible_covariances
    from ..contracts.model.inference_kernel import validate_inference_kernel

    if step["operation_id"] != "model.genesis" or len(state["model_branches"]) != 1:
        return None
    branch = state["model_branches"][0]
    model_id, run_id = branch["model_id"], branch["run_id"]
    spec = {"model_family": "ols", "branches": [
        {"branch_id": branch["branch_id"], "outcome": outcome, "predictors": predictors}]}
    if derived is not None and "source" in step["spec"]:
        spec["source"] = {"from_step": "did_interaction", "output": "produced_dataset"}
    covariance = branch["branch_spec"].get("covariance")
    if "covariance" in step["spec"]:
        spec["covariance"] = covariance
    if (not same_request(step["spec"], spec) or covariance not in source_eligible_covariances("ols")
            or branch["branch_spec"] != {"model_family": "ols", "outcome": outcome, "predictors": predictors,
                                         "covariance": covariance, "categorical": [], "polynomials": []}
            or f"{run_id}:{model_id}" not in state["artifact_ids"] or model_id not in branch["artifact_ids"]):
        return None
    model = registry.entry(run_id, model_id)
    kernel_ref = {"run_id": run_id, "artifact_id": "inference_kernel_" + model_id}
    kernel = registry.small_json(kernel_ref, "inference_kernel")
    if (model["artifact_type"] != "model_result" or not kernel or kernel.inputs != (model_id,)
            or kernel.sha256 != branch["inference_kernel_sha256"] or kernel.payload["model_id"] != model_id):
        return None
    validate_inference_kernel(kernel.payload)
    terms = kernel.payload["param_names"]
    if (kernel.payload["model_type"] != "ols" or terms != ["Intercept", *predictors]
            or kernel.payload["weights"] != "none" or not all(_numeric(v) for v in kernel.payload["params"])):
        return None
    run = registry.runs / run_id
    lineage = read_completion_dataset_source(run, include_contract=True)
    if not lineage:
        return None
    expected = derived or source
    if lineage["source"] != {"run_id": expected["run_id"], "artifact_id": expected["artifact_id"],
                             "sha256": expected["content_sha256"] if derived else expected["sha256"]}:
        return None
    cleaned, = model["inputs"]
    clean = registry.entry(run_id, cleaned)
    raw_id, = clean["inputs"]
    raw = registry.entry(run_id, raw_id)
    facts = lineage["contract_summary"]
    if (clean["artifact_type"] != "processed_data" or raw["artifact_type"] != "raw_data"
            or raw["sha256"] != lineage["upload_sha256"] or facts["model_type"] != "ols"
            or facts["y"] != outcome or facts["x"] != predictors or facts["covariance"] != covariance):
        return None
    return ({"run_id": run_id, "artifact_id": model_id, "sha256": model["sha256"]},
            {**kernel_ref, "sha256": kernel.sha256}, kernel.payload["params"][-1], kernel.payload["nobs"])


def _design_inputs(registry, source, design, steps, states, *, descriptive=False):
    parent = None
    cell_source = source
    used = {"pre", "post", "fit", "did_interaction"}
    if "complete_sample" in steps:
        parent = "complete_sample"
        used.add(parent)
        columns = [design[k] for k in ("outcome", "group", "period")]
        step = steps[parent]
        if step["operation_id"] != "data.subset" or step["spec"] != {
                "columns": columns, "filters": [{"column": col, "op": "not_missing"} for col in columns]}:
            return None
        child = states[parent]["produced_dataset"]
        cell_source = {k: child[k] for k in ("run_id", "artifact_id", "node_ref")}
        cell_source["sha256"] = child["content_sha256"]
        item = registry.entry(cell_source["run_id"], cell_source["artifact_id"])
        if item["sha256"] != cell_source["sha256"] or item["inputs"] != [source["artifact_id"]]:
            return None
    for name in ("pre", "post"):
        if steps[name]["operation_id"] != "statistical.explore" or steps[name].get("depends_on", []) != ([parent] if parent else []):
            return None
    if descriptive:
        if set(steps) != used - {"fit", "did_interaction"}:
            return None
        return cell_source, []
    current = cell_source["artifact_id"]
    predictors = []
    for col, levels, name in ((design["group"], [design["control"], design["treated"]], "did_treated"),
                              (design["period"], [design["pre"], design["post"]], "did_post")):
        if name in steps:
            step = steps[name]
            spec = step["spec"]
            mapping = {str(int(v) if isinstance(v, float) and v.is_integer() else v): i for i, v in enumerate(levels)}
            if (step["operation_id"] != "data.feature_recipe" or spec["recipe_operation_id"] != "recode"
                    or spec["inputs"] != [col] or spec["parameters"] != {"input": col, "mapping": mapping}
                    or step.get("depends_on", []) != ([parent] if parent else [])):
                return None
            produced = states[name]["produced_dataset"]
            item = registry.entry(source["run_id"], produced["artifact_id"])
            if item["inputs"] != [current] or item["sha256"] != produced["content_sha256"]:
                return None
            current = produced["artifact_id"]
            used.add(name)
            parent = name
            col = spec["output"]
        elif levels != [0, 1]:
            return None
        predictors.append(col)
    interaction = steps["did_interaction"]
    spec = interaction["spec"]
    if (used != set(steps) or interaction["operation_id"] != "data.feature_recipe"
            or spec["recipe_operation_id"] != "interaction" or spec["inputs"] != predictors
            or spec["parameters"] != {"left": predictors[0], "right": predictors[1]}
            or interaction.get("depends_on", []) != ([parent] if parent else [])
            or steps["fit"]["depends_on"] != ["did_interaction"]):
        return None
    result = states["did_interaction"]["produced_dataset"]
    item = registry.entry(source["run_id"], result["artifact_id"])
    if item["inputs"] != [current] or item["sha256"] != result["content_sha256"]:
        return None
    return cell_source, [*predictors, spec["output"]]


def verified_fit(registry, source, record, states, *, outcome=None, term=None, design=None):
    """Bind the declared single term or four-cell contrast to the persisted fit and source."""
    steps = {s["step_id"]: s for s in record.changes["steps"]}
    if (len(steps) != len(record.changes["steps"]) or set(steps) != set(states)
            or any(s["status"] != "completed" or s.get("error") for s in states.values())):
        return None
    cells, refs = [], []
    if design is None:
        if len(steps) != 1 or not outcome or not term:
            return None
        step_id = next(iter(steps))
        kind = steps[step_id]["spec"].get("model_family")
        fitted = _branch_model(registry, source, record, steps[step_id], states[step_id], outcome, [term])
    else:
        if not design or outcome is not None or term is not None:
            return None
        kind = design["id"]
        bound = _design_inputs(registry, source, design, steps, states)
        if not bound:
            return None
        cell_source, predictors = bound
        term = predictors[-1]
        fitted = _branch_model(registry, source, record, steps["fit"], states["fit"], design["outcome"],
                               predictors, derived=states["did_interaction"]["produced_dataset"])
        summaries = _cells(registry, cell_source, design, states)
        if not summaries:
            return None
        cells, refs = summaries
    if not fitted:
        return None
    ref, kernel_ref, estimate, nobs = fitted
    if not _numeric(estimate):
        return None
    if cells:
        c0, t0, c1, t1 = (cell["mean"] for cell in cells)
        if (nobs != sum(cell["n"] for cell in cells)
                or not math.isclose(estimate, (t1 - t0) - (c1 - c0), abs_tol=1e-10, rel_tol=1e-10)):
            return None
    evidence = {"kind": kind, "estimate": estimate, "term": term, "source": source, "model": ref, "kernel": kernel_ref,
                "operation_record_id": record.record_id}
    if cells:
        evidence.update(cells=cells, cell_sources=refs, roles=design)
    return evidence


def single_capability_result(root, record, step, *, pack_family=None):
    """Return a registered result only for the specified one-step research workflow."""
    from ..contracts.model.execution_profile import declares_fit_policy
    from ..contracts.model.result_versions import FIT_POLICY_KEY, recorded_fit_policy

    source = {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]}
    workflow = record.outputs["workflow_state"]
    key = step["step_id"]
    state = workflow["steps"][key]
    saved, = record.changes["steps"]
    if declares_fit_policy(step["operation_id"]):
        settings = saved["spec"].get("options", {})
        options = step["spec"].get("options", {})
        if FIT_POLICY_KEY in settings and FIT_POLICY_KEY not in options:
            options = {**options, FIT_POLICY_KEY: recorded_fit_policy(settings)}
            step = {**step, "spec": {**step["spec"], "options": options}}
    declared = {"depends_on": [], "expected_artifacts": [], **step}
    if (not same_request({"depends_on": [], "expected_artifacts": [], **saved}, declared)
            or list(workflow["steps"]) != [key]
            or state["status"] != "completed" or state["result_fingerprint"] != state["fingerprint"]
            or workflow["workflow_id"] != record.outputs["workflow_id"]
            or registered_workflow_source(root, record.target).view() != source):
        raise ValueError("unverified workflow step")
    artifact_id, = state["artifact_ids"]
    ref = {"run_id": source["run_id"], "artifact_id": artifact_id}
    kind = "p7_analysis" if pack_family else "workflow_capability_result"
    artifact = ResearchProducts(root).small_json(ref, kind)
    operation = step["operation_id"]
    expected = dict(source, workflow_id=workflow["workflow_id"], workflow_step_id=key,
                    workflow_step_fingerprint=state["fingerprint"], operation_id=operation)
    if pack_family:
        expected["pack_family"] = pack_family
    if (not matches_step_receipt(state, artifact) or artifact.payload["source"] != expected
            or artifact.payload["result"]["operation_id"] != operation):
        raise ValueError("unverified capability result")
    if pack_family:
        if artifact.payload.get("schema_version") != "workbench.workflow.p7-pack/v1":
            raise ValueError("unverified pack schema")
    elif not same_request(artifact.payload["request"], dict(step["spec"], operation_id=operation)):
        raise ValueError("unverified capability request")
    return artifact.payload["result"], f"{source['run_id']}:{artifact_id}"


def two_period_results(root, record, design):
    """Publish statistics from the confirmed step receipts and their registered artifacts."""
    registry = ResearchProducts(root)
    states = record.outputs["workflow_state"]["steps"]
    source = {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]}
    if registered_workflow_source(root, record.target).view() != source:
        raise ValueError("unverified source")
    fitted = None
    if "fit" in states:
        fitted = verified_fit(registry, source, record, states, design=design)
        if not fitted:
            raise ValueError("unverified interaction")
        cells, refs = fitted["cells"], fitted["cell_sources"]
    else:
        steps = {step["step_id"]: step for step in record.changes["steps"]}
        cell_source, _ = _design_inputs(registry, source, design, steps, states, descriptive=True)
        cells, refs = _cells(registry, cell_source, design, states)
    results = []

    def add(label, value, sources):
        if not math.isfinite(value):
            raise ValueError("non-finite result")
        results.append({"label": label, "value": value,
                        "refs": [f"{ref['run_id']}:{ref['artifact_id']}" for ref in sources]})

    for cell, ref in zip(cells, (refs[0], refs[0], refs[1], refs[1]), strict=True):
        add(f"{cell['group'].title()} {cell['period']} mean (n={cell['n']})", cell["mean"], [ref])
    c0, t0, c1, t1 = (cell["mean"] for cell in cells)
    add("Treated change", t1 - t0, refs)
    add("Control change", c1 - c0, refs)
    add("Difference in differences", (t1 - t0) - (c1 - c0), refs)
    if fitted:
        add("OLS interaction", fitted["estimate"], [fitted["model"], fitted["kernel"]])
        kernel = registry.small_json(fitted["kernel"], "inference_kernel").payload
        if kernel["vcov"] is not None:
            estimator = kernel["covariance_estimator"]
            add("Unadjusted standard error" if estimator == "nonrobust" else f"{estimator} standard error",
                math.sqrt(kernel["vcov"][-1][-1]), [fitted["kernel"]])
        else:
            results.append({"label": "Standard error", "value": "No covariance matrix was recorded.", "refs": []})
    return results, min(cell["n"] for cell in cells), fitted is not None
