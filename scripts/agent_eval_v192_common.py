"""Capture and verify synthetic matched fits without a model or agent workflow."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from agent_eval.common_evidence import assess_claim, file_digest, read_witness
from agent_eval.tasks import dev_tasks
from agent_eval_v192_generic import proposed_inventory, runtime_policy
from agent_eval_v192_science import PYTHON, SITE, digest
from workbench.native_containment import ContainmentRequest, DarwinExecutionSpec, DarwinExperimentalExecutor
from workbench.native_containment.host import HostContainmentAssessment
from workbench.native_containment.platform_darwin import DarwinCanaryHarness
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


CASES = {"cs_ovb.specific": ("ols", "log_wage", ["education", "experience", "test_score"]),
         "binary_logit.goal": ("logit", "owns_home", ["income_k", "age", "urban"]),
         "count_overdispersed.specific": ("glm:poisson", "visits", ["program", "age"])}
PYTHON_FIT = """
import csv, json, sys
from pathlib import Path
sys.path.insert(0, SITE)
import numpy as np
with Path(__file__).with_name("data.csv").open() as f:
    rows = list(csv.DictReader(f))
y = np.array([float(r[outcome]) for r in rows])
X = np.array([[1.] + [float(r[c]) for c in predictors] for r in rows])
if family == "ols":
    beta = np.linalg.lstsq(X,y,rcond=None)[0]
else:
    beta = np.zeros(X.shape[1])
    for _ in range(60):
        linear = X @ beta
        mu = np.exp(linear) if family == "glm:poisson" else 1/(1+np.exp(-linear))
        weights = mu if family == "glm:poisson" else mu*(1-mu)
        step = np.linalg.solve(X.T @ (weights[:, None]*X), X.T @ (y-mu))
        beta += step
        if np.max(abs(step)) < 1e-12:
            break
    else:
        raise ValueError("fit did not converge")
print(json.dumps(dict(family=family, outcome=outcome, predictors=predictors, nobs=len(y), estimate=float(beta[1]))))
"""


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def capture(root, inventory):
    root.mkdir(exist_ok=False)
    policy = runtime_policy()
    harness = DarwinCanaryHarness(python_executable=str(PYTHON), backend_executable="/usr/bin/sandbox-exec")
    canary = harness.run(policy)
    assessment = HostContainmentAssessment.from_canary(assessment_id="a03.paired", host=harness.discover_identity(),
        profile_id=policy.profile_id, result=canary, validity_revision=1, control_sequence=0)
    write(root / "canary.json", {"result":asdict(canary), "assessment":asdict(assessment)})
    if canary.status != "supported":
        raise ValueError("unsupported canary")
    tasks = {t.id:t for t in dev_tasks()}
    witness = []
    for task_id, (family, outcome, predictors) in CASES.items():
        directory = root / task_id
        inputs, output = directory / "input", directory / "output"
        inputs.mkdir(parents=True)
        output.mkdir()
        csv = inputs / "data.csv"
        task = tasks[task_id]
        task.scenario.frame(task.seed).to_csv(csv, index=False)
        position = inventory[task_id]
        if file_digest(csv) != position["csv_sha256"]:
            raise ValueError("fixture differs")
        common = dict(task=task_id, prompt_sha256=position["prompt_sha256"], csv_sha256=position["csv_sha256"],
                      family=family, outcome=outcome, predictors=predictors)
        project = create_project(directory, "project")
        run = run_workflow(project.root, [csv], mode="auto", model_type=family, y=outcome, x=predictors)
        if run["status"] != "completed":
            raise ValueError(run["status"])
        run_root = project.root / "runs" / run["run_id"]
        products = [p for p in (run_root / "model_results").glob("*.json")
                    if "coefficients" in json.loads(p.read_bytes())]
        if len(products) != 1:
            raise ValueError("product fit is ambiguous")
        script = inputs / "fit.py"
        script.write_text(f"SITE={str(SITE)!r}\nfamily={family!r}\noutcome={outcome!r}\npredictors={predictors!r}\n"+PYTHON_FIT)
        code = script.read_bytes()
        with csv.open("rb") as stream:
            bundle = hashlib.file_digest(stream, "sha256")
        bundle.update(code)
        request = ContainmentRequest("a03."+task_id, "a03."+task_id, digest(code),
            bundle.hexdigest(), digest(str(output).encode()), policy.content_digest, file_digest(Path(__file__)))
        spec = DarwinExecutionSpec(request.input_bundle_ref, request.output_namespace_ref, PYTHON, file_digest(PYTHON),
                                   ("-I",str(script)), inputs, output, (SITE,))
        executor = DarwinExperimentalExecutor(resolver=lambda r: spec if r == request else None, assessment_ref=assessment.content_digest)
        receipt = executor(request, policy, canary)
        write(directory / "execution.json", asdict(receipt))
        write(directory / "request.json", asdict(request))
        if receipt.status != "completed":
            raise ValueError(receipt.reason_code)
        files = {"arboris":{"result":products[0], "csv":csv,"form":run_root / "run_inputs.json",
                           "snapshot":run_root / "raw_snapshot/data.csv"},
                 "python":{"result":output / ".workbench-stdout", "execution":directory / "execution.json",
                           "request":directory / "request.json","script":script,"csv":csv,"canary":root / "canary.json"}}
        for arm, sources in files.items():
            witness.append({**common, "arm":arm, "files":{k:[str(p.relative_to(root)),file_digest(p)] for k,p in sources.items()}})
    write(root / "witness.json", witness)
    return file_digest(root / "witness.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("capture","verify"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pin")
    args = parser.parse_args()
    root = args.out.resolve()
    inventory = {r["task"]:r for r in proposed_inventory() if r["suite"] == "dev"}
    pin = capture(root, inventory) if args.command == "capture" else args.pin
    rows = read_witness(root, pin, inventory)
    if len(rows) != 2 * len(CASES) or {(r["task"],r["arm"]) for r in rows} != {(k,a) for k in CASES for a in ("arboris","python")}:
        raise ValueError("incomplete or ambiguous capture")
    example = rows[0]
    probes = {
        "positive": (example, rows, "supported"),
        "wrong_value": ({**example, "estimate": example["estimate"] + 1}, rows, "wrong_value"),
        "missing_sample": ({k:v for k,v in example.items() if k != "nobs"}, rows, "missing_field"),
        "wrong_task": ({**example, "task": rows[-1]["task"]}, rows, "binding_mismatch"),
        "wrong_arm": ({**example, "arm": "python"}, rows, "binding_mismatch"),
        "wrong_source": ({**example, "receipt_sha256": "0" * 64}, rows, "binding_mismatch"),
        "wrong_data": ({**example, "csv_sha256": "0" * 64}, rows, "binding_mismatch"),
        "no_receipt": (example, [], "missing_evidence"),
        "ambiguous": (example, [example, example], "ambiguous"),
        "text_only": ("OLS slope is " + str(example["estimate"]), rows, "text_only"),
    }
    checks = {name: assess_claim(claim, source) for name, (claim, source, _) in probes.items()}
    if any(checks[name] != expected for name, (_, _, expected) in probes.items()):
        raise ValueError("synthetic evidence control gave the wrong result")
    statuses = [assess_claim(r, rows) for r in rows]
    if any(status != "supported" for status in statuses):
        raise ValueError("captured evidence failed verification")
    print(json.dumps(dict(pin=pin, rows=rows, statuses=statuses, controls=checks), indent=2))


if __name__ == "__main__":
    main()
