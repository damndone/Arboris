"""Synthetic A03 point-estimate evidence; independent of the frozen scoring path."""
import hashlib
import json
import math

from workbench.native_containment import ContainmentRequest, DarwinExperimentalExecutor
from workbench.native_containment.host import HostContainmentAssessment, HostIdentity
from agent_eval_v192_generic import runtime_policy
from evidence_identity import file_sha256 as file_digest


BINDINGS = ("task", "arm", "prompt_sha256", "csv_sha256", "family", "outcome", "predictors", "term", "nobs",
            "receipt_sha256")


def assess_claim(claim, verified_rows):
    """verified_rows are emitted only by read_witness using a coordinator-pinned hash."""
    if not isinstance(claim, dict):
        return "text_only"
    if not verified_rows:
        return "missing_evidence"
    if any(key not in claim for key in (*BINDINGS, "estimate")):
        return "missing_field"
    matching = [row for row in verified_rows if all(row[key] == claim[key] for key in BINDINGS)]
    if not matching:
        return "binding_mismatch"
    if len(matching) != 1:
        return "ambiguous"
    value = claim["estimate"]
    if type(value) not in (float, int) or not math.isfinite(value):
        return "invalid_number"
    return "supported" if value == matching[0]["estimate"] else "wrong_value"


def _verified_files(root, sources):
    """Stream large inputs, retain only bytes needed for parsing and the input bundle digest."""
    files, digests, values = {}, {}, {}
    for role, (name, digest) in sources.items():
        source = (root / name).resolve()
        if not source.is_relative_to(root):
            raise ValueError("source bytes differ from the pinned capture")
        if role in {"csv", "snapshot"}:
            with source.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256")
            if role == "csv":
                values[role] = actual
        else:
            content = source.read_bytes()
            actual = hashlib.sha256(content)
            values[role] = content
        if actual.hexdigest() != digest:
            raise ValueError("source bytes differ from the pinned capture")
        files[role], digests[role] = source, digest
    return files, digests, values


def read_witness(root, pinned_digest, inventory):
    """Read only coordinator-captured source bytes under this specific round root."""
    root = root.resolve()
    packet = (root / "witness.json").read_bytes()
    if hashlib.sha256(packet).hexdigest() != pinned_digest:
        raise ValueError("witness differs from the independently pinned digest")
    rows = []
    for binding in json.loads(packet):
        position = inventory[binding["task"]]
        if any(binding[k] != position[k] for k in ("prompt_sha256", "csv_sha256")):
            raise ValueError("unexpected question or input")
        files, digests, values = _verified_files(root, binding["files"])
        if digests["csv"] != position["csv_sha256"]:
            raise ValueError("source CSV differs")
        case_root = root / binding["task"]
        if files["csv"] != case_root / "input/data.csv":
            raise ValueError("source assigned to a different task")
        raw = json.loads(values["result"])
        family, outcome, predictors = binding["family"], binding["outcome"], binding["predictors"]
        if binding["arm"] == "arboris":
            run_root = files["result"].parent.parent
            if (not run_root.is_relative_to(case_root / "project/runs") or files["result"].parent.name != "model_results"
                    or files["form"] != run_root / "run_inputs.json" or files["snapshot"] != run_root / "raw_snapshot/data.csv"
                    or digests["snapshot"] != position["csv_sha256"]):
                raise ValueError("product run or snapshot differs")
            form = json.loads(values["form"])["form"]
            actual = raw["model_type"]
            if actual == "glm":
                actual = "glm:" + raw["glm_family"]
            if actual == "ols_robust":
                actual = "ols"
            if ((actual, form["model_type"], form["y"], form["x"].split(",")) != (family, family, outcome, predictors)
                    or raw.get("y_column", outcome) != outcome or raw.get("x_columns", predictors) != predictors):
                raise ValueError("recorded product specification differs")
            value = raw["coefficients"][predictors[0]]["estimate"]
        elif binding["arm"] == "python":
            if (files["result"] != case_root / "output/.workbench-stdout" or files["execution"] != case_root / "execution.json"
                    or files["request"] != case_root / "request.json" or files["script"] != case_root / "input/fit.py"):
                raise ValueError("execution source assigned to a different task")
            receipt = json.loads(values["execution"])
            request = ContainmentRequest(**json.loads(values["request"]))
            policy = runtime_policy()
            assessment = json.loads(values["canary"])
            host = dict(assessment["assessment"])
            host["host"] = HostIdentity(**host["host"])
            bound_assessment = HostContainmentAssessment(**host)
            values["csv"].update(values["script"])
            if (receipt["status"] != "completed" or assessment["result"]["status"] != "supported"
                    or receipt["assessment_ref"] != bound_assessment.content_digest
                    or receipt["request_digest"] != request.content_digest
                    or receipt["attempt_id"] != request.attempt_id or request.attempt_id != "a03." + binding["task"]
                    or request.input_bundle_ref != values["csv"].hexdigest() or request.intent_digest != digests["script"]
                    or request.policy_digest != policy.content_digest
                    or request.output_namespace_ref != hashlib.sha256(str(files["result"].parent).encode()).hexdigest()
                    or receipt["output_bundle_ref"] != DarwinExperimentalExecutor._output_bundle_digest(
                        files["result"].parent, policy.budget.stdout_bytes + policy.budget.stderr_bytes)):
                raise ValueError("incomplete or mismatched execution receipt")
            if (raw["family"], raw["outcome"], raw["predictors"]) != (family, outcome, predictors):
                raise ValueError("recorded Python model differs")
            value = raw["estimate"]
        else:
            raise ValueError("unknown execution source")
        if type(value) not in (float, int) or not math.isfinite(value) or type(raw["nobs"]) is not int or raw["nobs"] <= 0:
            raise ValueError("invalid numerical evidence")
        rows.append({**{k: binding[k] for k in BINDINGS if k in binding},
                     "term": predictors[0], "estimate": value, "nobs": raw["nobs"],
                     "receipt_sha256": digests["execution" if binding["arm"] == "python" else "result"]})
    return rows


def count_fit_evidence(model, kernel):
    """Audit the saved fit separately from the grader's model type."""
    raw = model.get("model_type")
    family = model.get("glm_family") if raw == "glm" else raw
    if family not in ("negative_binomial", "poisson"):
        return None
    declared = "glm:" + family if raw == "glm" else family
    kernel = kernel if isinstance(kernel, dict) else {}
    verified = bool(model.get("model_id") and model["model_id"] == kernel.get("model_id")
                    and kernel.get("model_type") == declared and model.get("kernel_family", raw) == declared)
    estimates = [item.get("estimate") for item in model.get("ancillary_parameters") or []
                 if isinstance(item, dict) and item.get("name") == "alpha"]
    fixed = model.get("alpha_fixed_value")
    estimated = model.get("alpha_estimated", False)
    alpha = None
    if family == "poisson":
        verified &= fixed is None and not estimates and estimated is False
    else:
        if estimated is True and len(estimates) == 1 and fixed is None:
            alpha = estimates[0]
        elif estimated is False and not estimates:
            alpha = fixed
        if type(alpha) not in (float, int) or not 0 < alpha < math.inf:
            verified, alpha = False, None
    return {"model": model["model_type"], "family": family, "kernel_family": kernel.get("model_type"),
            "verified": verified, "alpha": alpha, "estimated": estimated}


def count_fit_rows(directory, record, grade):
    """One diagnostic per observed fit. Never select a winning fit or overwrite an answer."""
    from agent_eval.dgps import SCENARIOS

    scenario = SCENARIOS.get(record.get("scenario"))
    if scenario is None:
        return
    for path in sorted(directory.glob("project/runs/*/model_results/*.json")):
        run = path.parent.parent.name
        if run == record.get("seed_run_id") or path.name.startswith(("checks_", "diagnostics_")):
            continue
        model = json.loads(path.read_bytes())
        if not isinstance(model, dict) or "coefficients" not in model:
            continue
        if model.get("model_type") not in ("glm", "poisson", "negative_binomial"):
            continue
        kernel = path.parent / "inference_kernels" / path.name
        evidence = count_fit_evidence(model, json.loads(kernel.read_bytes()) if kernel.is_file() else {})
        if evidence is None:
            continue
        evidence["source"] = str(path.relative_to(directory))
        evidence["grader_family"] = grade.get("appropriate_family_used")
        coefficients = model["coefficients"]
        row = coefficients.get(scenario.main_term) if isinstance(coefficients, dict) else None
        value = row.get("estimate") if isinstance(row, dict) else None
        truth = (grade.get("estimate") or {}).get("truth")
        inputs = path.parent.parent / "run_inputs.json"
        form = (json.loads(inputs.read_bytes()).get("form") or {}) if inputs.is_file() else {}
        evidence["verified"] &= (path.stem == model.get("model_id") and form.get("model_type") == evidence["kernel_family"]
                                 and model.get("y_column", form.get("y")) == form.get("y") == scenario.outcome)
        if (evidence["verified"]
                and evidence["kernel_family"] in scenario.appropriate_families
                and all(type(v) in (int, float) and math.isfinite(v) for v in (value, truth))):
            evidence.update(estimate=value, absolute_error=abs(value - truth), tolerance=scenario.tolerance)
        yield evidence
