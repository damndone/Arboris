"""Synthetic A03 point-estimate evidence; independent of the frozen scoring path."""
import hashlib
import json
import math

from workbench.native_containment import ContainmentRequest, DarwinExperimentalExecutor
from workbench.native_containment.host import HostContainmentAssessment, HostIdentity
from agent_eval_v192_generic import runtime_policy


BINDINGS = ("task", "arm", "prompt_sha256", "csv_sha256", "family", "outcome", "predictors", "term", "nobs",
            "receipt_sha256")


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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


def read_witness(root, pinned_digest, inventory):
    """Read only coordinator-captured source bytes under this specific round root."""
    path = root / "witness.json"
    if file_digest(path) != pinned_digest:
        raise ValueError("witness differs from the independently pinned digest")
    rows = []
    for binding in json.loads(path.read_bytes()):
        position = inventory[binding["task"]]
        if any(binding[k] != position[k] for k in ("prompt_sha256", "csv_sha256")):
            raise ValueError("unexpected question or input")
        files = {}
        for role, (name, digest) in binding["files"].items():
            source = (root / name).resolve()
            if not source.is_relative_to(root.resolve()) or file_digest(source) != digest:
                raise ValueError("source bytes differ from the pinned capture")
            files[role] = source
        if file_digest(files["csv"]) != position["csv_sha256"]:
            raise ValueError("source CSV differs")
        case_root = root.resolve() / binding["task"]
        if files["csv"] != case_root / "input/data.csv":
            raise ValueError("source assigned to a different task")
        raw = json.loads(files["result"].read_bytes())
        family, outcome, predictors = binding["family"], binding["outcome"], binding["predictors"]
        if binding["arm"] == "arboris":
            run_root = files["result"].parent.parent
            if (not run_root.is_relative_to(case_root / "project/runs") or files["result"].parent.name != "model_results"
                    or files["form"] != run_root / "run_inputs.json" or files["snapshot"] != run_root / "raw_snapshot/data.csv"
                    or file_digest(files["snapshot"]) != position["csv_sha256"]):
                raise ValueError("product run or snapshot differs")
            form = json.loads(files["form"].read_bytes())["form"]
            actual = raw["model_type"]
            if actual == "glm":
                actual = "glm:" + raw["glm_family"]
            if actual == "ols_robust":
                actual = "ols"  # Same coefficient estimator; no covariance comparison is made.
            if ((actual, form["model_type"], form["y"], form["x"].split(",")) != (family, family, outcome, predictors)
                    or raw.get("y_column", outcome) != outcome or raw.get("x_columns", predictors) != predictors):
                raise ValueError("recorded product specification differs")
            value = raw["coefficients"][predictors[0]]["estimate"]
        elif binding["arm"] == "python":
            if (files["result"] != case_root / "output/.workbench-stdout" or files["execution"] != case_root / "execution.json"
                    or files["request"] != case_root / "request.json" or files["script"] != case_root / "input/fit.py"):
                raise ValueError("execution source assigned to a different task")
            receipt = json.loads(files["execution"].read_bytes())
            request = ContainmentRequest(**json.loads(files["request"].read_bytes()))
            policy = runtime_policy()
            assessment = json.loads(files["canary"].read_bytes())
            host = dict(assessment["assessment"])
            host["host"] = HostIdentity(**host["host"])
            bound_assessment = HostContainmentAssessment(**host)
            expected_input = hashlib.sha256(files["csv"].read_bytes() + files["script"].read_bytes()).hexdigest()
            if (receipt["status"] != "completed" or assessment["result"]["status"] != "supported"
                    or receipt["assessment_ref"] != bound_assessment.content_digest
                    or receipt["request_digest"] != request.content_digest
                    or receipt["attempt_id"] != request.attempt_id or request.attempt_id != "a03." + binding["task"]
                    or request.input_bundle_ref != expected_input or request.intent_digest != file_digest(files["script"])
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
                     "receipt_sha256": file_digest(files.get("execution", files["result"]))})
    return rows
