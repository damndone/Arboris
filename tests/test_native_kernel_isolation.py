"""Numerical kernels compute the same bits with the Agent, HTTP layer and network disabled."""
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"

DISABLE = """
import socket, sys
for name in ("workbench.agent", "workbench.llm", "workbench.http", "workbench.api", "fastapi", "starlette",
             "uvicorn", "httpx", "openai", "anthropic"):
    sys.modules[name] = None
def refuse(*args, **kwargs):
    raise OSError("network disabled")
socket.socket.connect = socket.socket.connect_ex = socket.create_connection = socket.getaddrinfo = refuse
"""

SAMPLE = """
import hashlib
import numpy as np
import pandas as pd
rng = np.random.default_rng(20261224)
x, noise = rng.exponential(size=(2, 120))
frame = pd.DataFrame({"x": x, "y": x + noise, "count": rng.poisson(np.exp(0.2 * x)), "z": x + rng.normal(size=120),
                      "unit": np.repeat(np.arange(12), 10), "period": np.tile(np.arange(10), 12)})
def show(*arrays):
    values = [np.asarray(value) for value in arrays]
    assert all(np.isfinite(value).all() for value in values)
    print(hashlib.sha256(b"".join(value.tobytes() for value in values)).hexdigest())
"""

COMPUTATIONS = {
    "ols": """
from workbench.estimation_v2.linear import fit_ols_inference_frame
fit = fit_ols_inference_frame(frame, y="y", regressors=["x"])
show(fit.coefficients, fit.hc3_covariance())
""",
    "poisson": """
from workbench.estimation_v2.poisson import fit_poisson_inference_frame
fit = fit_poisson_inference_frame(frame, y="count", regressors=["x"])
show(fit.coefficients, fit.hc0_covariance())
""",
    "two_stage_least_squares": """
from workbench.estimation_v2.iv import fit_2sls_frame
show(fit_2sls_frame(frame, y="y", exog=[], endog=["x"], instruments=["z"]).coefficients)
""",
    "two_way_within": """
from workbench.estimation_v2.within import fit_two_way_homoskedastic_frame
show(fit_two_way_homoskedastic_frame(frame, y="y", regressors=["x"], entity="unit", time="period").coefficients)
""",
    "rank_correlation": """
from workbench.stats_v2 import rank_correlations
result = rank_correlations(frame["x"].to_numpy(), frame["y"].to_numpy())
show(*(result.values() if isinstance(result, dict) else result))
""",
    "bootstrap": """
from workbench.native_kernels import bootstrap_statistics
show(bootstrap_statistics(frame["x"].to_numpy(), np.arange(20, dtype=np.uint64), "mean"))
""",
    "column_checks": """
from workbench.data_v2 import all_finite, bounded_distinct_count
show(all_finite(frame["x"].to_numpy()), bounded_distinct_count(frame["unit"], limit=20))
""",
    "causal_order": """
from workbench.native_causal_graph import direct_lingam_order
show(direct_lingam_order(frame[["x", "y"]].to_numpy()))
""",
}


def run_python(code):
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=BACKEND, capture_output=True, text=True,
                            timeout=60, env={"PYTHONPATH": str(BACKEND), "PATH": "/usr/bin:/bin"})
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout.strip()


@pytest.mark.parametrize("name", COMPUTATIONS)
def test_kernel_result_does_not_depend_on_agent_http_or_network(name):
    code = SAMPLE + COMPUTATIONS[name]
    isolated = run_python(DISABLE + code)
    assert len(isolated) == 64
    assert isolated == run_python(code)


FINITE_CHANGE = """
import json, sys
from pathlib import Path
from workbench.estimation_v2.finite_change import logit_average_change
root = Path({root!r})
kernel = json.loads((root / {kernel!r}).read_text())
result = logit_average_change(root, kernel, variable="x1", increment=1)
print({{name: value.hex() if isinstance(value, float) else value for name, value in sorted(result.items())}})
"""


def test_finite_change_reads_a_saved_fit_without_agent_http_or_network(tmp_path):
    from workbench.contracts.model.inference_kernel import kernel_relative_path
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    project = create_project(tmp_path, "logit")
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    outcome = run_workflow(project.root, [source], mode="auto", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    assert outcome["status"] == "completed", outcome
    code = FINITE_CHANGE.format(root=str(project.root / "runs" / outcome["run_id"]),
                                kernel=str(kernel_relative_path("logit_1")))
    isolated = run_python(DISABLE + code)
    assert "'estimate': '0x1." in isolated
    assert isolated == run_python(code)


@pytest.mark.parametrize("attempt,reason", [
    ("import workbench.agent", "import of workbench.agent halted"),
    ("import workbench.http", "import of workbench.http halted"),
    ("import fastapi", "import of fastapi halted"),
    ("import urllib.request; urllib.request.urlopen('http://127.0.0.1:9')", "network disabled")])
def test_isolation_blocks_what_it_claims_to_block(attempt, reason):
    guarded = f"{DISABLE}\ntry:\n    {attempt}\nexcept (ImportError, OSError) as error:\n    print(error)\n"
    assert reason in run_python(guarded)


@pytest.mark.parametrize("module", ["econometrics.runner", "orchestrator", "services.manual_operations",
                                    *(f"estimation_v2.{path.stem}" for path in
                                      sorted((BACKEND / "workbench" / "estimation_v2").glob("[!_]*.py")))])
def test_a_computation_module_loads_without_a_web_framework(module):
    blocked = "import sys\nfor name in ('fastapi', 'starlette', 'uvicorn'):\n    sys.modules[name] = None\n"
    run_python(f"{blocked}import workbench.{module}")
