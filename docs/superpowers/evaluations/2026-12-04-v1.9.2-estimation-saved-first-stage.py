"""Audit the manual first-stage table against R and Stata on its saved IV sample."""
import argparse
import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from workbench.app import app
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def first_stages(directory, source):
    project = create_project(directory, "iv").root
    fit = run_workflow(project, [source], mode="auto", model_type="iv_2sls", y="y",
                       x=["x1"], iv_endog=["xe2", "xe1"], iv_instruments=["z2", "z1"],
                       covariance="robust", estimation_engine="v1")
    assert fit["status"] == "completed", fit
    owner = fit["run_id"]
    target = dict(kind="dataset_node", node_id="stage:cleaned", artifact_id="cleaned_dataset", run_id=owner)
    step = dict(step_id="stage", operation_id="iv.first_stage",
                spec=dict(model_ref="model:iv_2sls_1", model_run_id=owner))
    params = dict(project_root=str(project))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        preview = client.post("/operations/run", params=params, json=dict(
            request_id="iv-evidence", mode="preview", target=target, steps=[step]))
        preview.raise_for_status()
        confirmation = {key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}
        confirm = client.post("/operations/run", params=params, json=dict(mode="confirm", **confirmation))
        confirm.raise_for_status()
        assert confirm.json()["status"] == "completed", confirm.text
        detail = client.get(f"/runs/{owner}", params=params)
        detail.raise_for_status()
        entry, = detail.json()["post_estimation_results"]
    assert entry["operation_id"] == "iv.first_stage"
    result = entry["result"]
    assert result["contract"] == "iv-first-stage.evidence.v1" and result["model_run_id"] == owner
    assert result["nobs"] == 38 and result["covariance"] == "HC0" and not result["strength_certified"]
    rows = []
    for equation, response in zip(result["equations"], ("xe2", "xe1"), strict=True):
        assert equation["dependent"] == response
        coefficients = equation["coefficients"]
        assert [c["term"] for c in coefficients] == ["Intercept", "x1", "z2", "z1"]
        test = equation["excluded_instruments_test"]
        assert test["df"] == 2 and test["reference_distribution"] == "chi2(2)"
        rows.append([*[c["estimate"] for c in coefficients], *[c["std_error"] for c in coefficients],
                     test["statistic"], test["p_value"]])
    return np.array(rows)


def references(directory, stata):
    r_script = directory / "compare.R"
    r_script.write_text('''d <- na.omit(read.csv("input.csv"))
X <- model.matrix(~x1+z2+z1, data=d)
rows <- lapply(c("xe2", "xe1"), function(name) {
    fit <- lm.fit(X, d[[name]])
    H <- solve(crossprod(X))
    V <- H %*% crossprod(X * fit$residuals) %*% H
    b <- fit$coefficients[3:4]
    W <- drop(crossprod(b, solve(V[3:4,3:4], b)))
    c(fit$coefficients, sqrt(diag(V)), W, pchisq(W, 2, lower.tail=FALSE))
})
options(digits=17)
write.table(do.call(rbind,rows), "r.txt", row.names=FALSE, col.names=FALSE)
''')
    subprocess.run(["Rscript", str(r_script)], cwd=directory, check=True)
    stata_script = directory / "compare.do"
    stata_script.write_text('''clear all
set type double
import delimited "input.csv", varnames(1) asdouble clear
drop if missing(y,x1,xe1,xe2,z1,z2)
assert _N == 38
file open output using "stata.txt", write text
foreach t in xe2 xe1 {
    quietly regress `t' x1 z2 z1, vce(robust)
    scalar hc0 = e(df_r)/e(N)
    foreach term in _cons x1 z2 z1 {
        file write output %24.17e (_b[`term']) " "
    }
    foreach term in _cons x1 z2 z1 {
        file write output %24.17e (_se[`term'] * sqrt(hc0)) " "
    }
    quietly test z2 z1
    scalar W = r(F)*r(df)/hc0
    file write output %24.17e (W) " " %24.17e (chi2tail(2,W)) _n
}
file close output
''')
    subprocess.run([stata, "-b", "do", str(stata_script)], cwd=directory, check=True)
    return {name: np.loadtxt(directory / f"{name}.txt") for name in ("r", "stata")}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--stata", default="/Applications/Stata/StataMP.app/Contents/MacOS/stata-mp")
    args = parser.parse_args()
    directory = args.directory.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.umask(0o077)
    os.environ["WORKBENCH_AGENT_RECOVERY_DIR"] = str(directory / "recovery")
    frame = pd.read_csv(Path(__file__).resolve().parents[3] /
                        "tests/fixtures/postestimation/iv_two_endogenous_v1811/data.csv").head(40).copy()
    frame.loc[1, "y"] = np.nan
    frame.loc[3, "xe2"] = np.nan
    source = directory / "input.csv"
    frame.to_csv(source, index=False)
    actual = first_stages(directory, source)
    errors = {}
    for name, reference in references(directory, args.stata).items():
        assert reference.shape == actual.shape
        np.testing.assert_allclose(actual, reference, rtol=1e-10, atol=0)
        errors[name] = dict(zip(("estimates","standard_errors","wald","p_value"), (
            float(np.max(np.abs((actual[:, block]-reference[:, block])/reference[:, block])))
            for block in (slice(0,4), slice(4,8), 8, 9)), strict=True))
    (directory/"errors.json").write_text(json.dumps(errors, indent=2))
    print(json.dumps(errors))


if __name__ == "__main__":
    main()
