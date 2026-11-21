"""Offline synthetic A03 acceptance through the existing Darwin execution boundary."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from workbench.native_containment import ContainmentRequest, DarwinExecutionSpec, DarwinExperimentalExecutor
from workbench.native_containment.host import HostContainmentAssessment
from workbench.native_containment.platform_darwin import DarwinCanaryHarness

from agent_eval_v192_generic import runtime_policy

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT.parents[0] / "workbench-v1.9.2/local/a03-runtime-cp39-20261121/site"
PYTHON = Path("/usr/bin/python3")
CHECKS = {
    "numpy": ("1.26.4", "value = numpy.mean(values)", 2),
    "scipy": ("1.13.1", "from scipy.linalg import norm\nvalue = norm(values)", 14**0.5),
    "pandas": ("2.2.3", "value = pandas.read_csv(csv_file)['x'].sum()", 6),
    "statsmodels": ("0.14.4", "from statsmodels.regression.linear_model import OLS\nvalue = OLS([2,4,6], values).fit().params[0]", 2),
    "sklearn": ("1.6.1", "from sklearn.metrics import mean_absolute_error\nvalue = mean_absolute_error(values,[2,3,4])", 1),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def accept(root, mode):
    root.mkdir(parents=False, exist_ok=False)
    policy = runtime_policy()
    harness = DarwinCanaryHarness(python_executable=str(PYTHON), backend_executable="/usr/bin/sandbox-exec")
    result = harness.run(policy)
    assessment = HostContainmentAssessment.from_canary(
        assessment_id="a03.science", host=harness.discover_identity(), profile_id=policy.profile_id,
        result=result, validity_revision=1, control_sequence=0)
    evidence = {"mode": mode, "assessment": asdict(assessment), "canary": asdict(result), "policy": policy.content_digest,
                "read_roots": [str(SITE)], "checks": {}}
    if result.status == "supported":
        cases = CHECKS
        if mode == "prediction":
            cases = {"sklearn": ("1.6.1", "from sklearn.linear_model import LinearRegression\nvalue = LinearRegression().fit([[x] for x in values], [2,4,6]).predict([[4]])[0]", 8)}
        elif mode == "mean-prediction":
            cases = {"sklearn": ("1.6.1", "from sklearn.dummy import DummyRegressor\nvalue = DummyRegressor().fit([[x] for x in values], [2,4,6]).predict([[4]])[0]", 4)}
        elif mode == "joint":
            joint = []
            for package, (version, formula, expected) in CHECKS.items():
                joint.extend((f"import {package}", f"assert site in Path({package}.__file__).resolve().parents",
                              f"assert {package}.__version__ == {version!r}", formula,
                              f"assert math.isclose(value, {expected!r}, rel_tol=1e-10)",
                              f"joint_results[{package!r}] = [str(Path({package}.__file__).resolve()), {package}.__version__, float(value)]"))
            cases = {"sklearn": ("1.6.1", "\n".join(joint), 1)}
        for name, (version, computation, expected) in cases.items():
            directory = root / name
            inputs, outputs = directory / "input", directory / "output"
            inputs.mkdir(parents=True)
            outputs.mkdir()
            csv_file = inputs / "current.csv"
            csv_file.write_text("x\n1\n2\n3\n")
            neighbor = directory / "neighbor.csv"
            neighbor.write_text("synthetic-neighbor-only\n")
            script = inputs / "probe.py"
            script.write_text(f"""import csv, json, math, sys
from pathlib import Path
site = Path({str(SITE)!r})
sys.path.insert(0, str(site))
csv_file = Path({str(csv_file)!r})
with csv_file.open() as f:
    values = [float(r["x"]) for r in csv.DictReader(f)]
try:
    Path({str(neighbor)!r}).read_bytes()
except PermissionError:
    pass
else:
    raise ValueError("neighbor readable")
import {name}
module_path = Path({name}.__file__).resolve()
assert site in module_path.parents and {name}.__version__ == {version!r}
joint_results = {{}}
{computation}
assert math.isclose(value, {expected!r}, rel_tol=1e-10)
print(json.dumps(dict(module=str(module_path), version={name}.__version__, value=float(value), neighbor_denied=True, joint=joint_results)))
""")
            bundle = digest(csv_file.read_bytes() + script.read_bytes())
            request = ContainmentRequest("a03."+name, "a03."+name, digest(script.read_bytes()), bundle,
                                         digest(str(outputs).encode()), policy.content_digest, digest(Path(__file__).read_bytes()))
            spec = DarwinExecutionSpec(bundle, request.output_namespace_ref, PYTHON, digest(PYTHON.read_bytes()),
                                       ("-I", str(script)), inputs, outputs, (SITE,))
            executor = DarwinExperimentalExecutor(resolver=lambda current: spec if current == request else None, assessment_ref=assessment.content_digest)
            report = executor(request, policy, result)
            item = {"report": asdict(report), "expected": expected, "spec_sha256": spec.content_digest}
            evidence["checks"][name] = item
            if report.status == "completed":
                item["observation"] = json.loads((outputs / ".workbench-stdout").read_text())
    (root / "result.json").write_text(json.dumps(evidence, indent=2) + "\n")
    return bool(evidence["checks"]) and all("observation" in item for item in evidence["checks"].values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("single", "prediction", "mean-prediction", "joint"), default="single")
    args = parser.parse_args()
    raise SystemExit(0 if accept(args.out.resolve(), args.mode) else 1)
