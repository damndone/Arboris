"""Build real local runs for the offline browser check. Use main_line.py preview NAME first.

.venv/bin/python evaluations/v1.9.2/main-line/browser_cases.py NAME [CASE ...]

Open /runs/RUN_ID?project_root=PROJECT on port 5273. Choose Table or inspect the
failure notice. Every invocation keeps its own manifest inside the preview.
Unknown-mode and unknown-field return 422 without creating a run. To repeat the
manual HTTP check only, stage a copy of the adjacent invalidRun.test.html in the
local Vite root during testing. Use the synthetic project and survey/glm.csv.
Keep the form out of the application. Try bad-limit with ordered.csv in the wizard.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/fixtures"
DESIGN = dict(survey_psu_col="psu", survey_strata_col="stratum")
WEIGHTED = dict(model_type="logit", x="x1,x2", y="chosen", sampling_weight="weight", **DESIGN)
ORDERED = dict(model_type="ordinal_logit", x="x,z", y="three")


def cases():
    survey = pd.read_csv(FIXTURES / "survey/glm.csv", float_precision="round_trip")
    ordered = pd.read_csv(FIXTURES / "ordered_cut_points/ordered.csv", float_precision="round_trip")
    for model, y in (("logit", "chosen"), ("probit", "chosen"), ("poisson", "visits")):
        yield model, survey, dict(WEIGHTED, model_type=model, y=y), ()
    yield "equal", survey, dict(WEIGHTED, sampling_weight=""), ()
    yield "ordered", ordered, ORDERED, ()
    yield "optional-prediction", ordered, dict(ORDERED, prediction_model_type="prediction_ridge", prediction_cv_folds=3), ()
    yield "ordered5", ordered, dict(ORDERED, y="five", model_options={"link": "probit"}), ()
    yield "unsupported", survey, dict(model_type="quantile_regression", x="x1", y="y", **DESIGN), ("survey_psu_col",)
    yield "unused", survey, dict(WEIGHTED, prediction_cv_folds="3"), ("prediction_cv_folds",)
    yield "weight-only", survey, dict(model_type="logit", x="x1", y="chosen", sampling_weight="weight"), ("weight",)
    yield "domain", survey, dict(WEIGHTED, survey_subpop="subpop > 10"), ("survey_subpop",)
    yield "invalid-domain", survey, dict(WEIGHTED, survey_subpop="x1 + 1"), ("survey_subpop",)
    yield "multiple", survey, dict(WEIGHTED, imputation={"method": "mice", "m": 3}), ("imputation",)
    yield "tests", survey, dict(WEIGHTED, statistical_tests={"reference_means": {"x1": 0}}), ("reference_means", "design")
    yield "missing", survey, dict(WEIGHTED, survey_psu_col="missing_unit"), ("missing_unit",)
    yield "blank", survey.assign(psu=survey.psu.mask(survey.index == 0, " ")), WEIGHTED, ("psu",)
    yield "infinite", survey.assign(x1=survey.x1.mask(survey.index == 0, -np.inf)), WEIGHTED, ("x1", "finite")
    yield "zero", survey.assign(weight=0), WEIGHTED, ("weight",)
    yield "negative", survey.assign(weight=survey.weight.mask(survey.index == 0, -1)), WEIGHTED, ("weight",)
    yield "empty", survey.assign(chosen=None), WEIGHTED, ("chosen",)
    yield "lonely", survey.iloc[:-5], WEIGHTED, ("h08",)
    yield "constant", survey.assign(x1=1), WEIGHTED, ("x1",)
    single = survey.assign(sector=np.where(survey.index == 0, "west", "east"), x1=survey.x1.mask(survey.index == 0))
    yield "one-level", single, dict(WEIGHTED, model_type="probit", x="sector,x1"), ("sector", "one level", "remove")
    many = pd.concat([survey] * 13, ignore_index=True)
    many["sector"] = "unit-" + many.index.astype(str)
    yield "many-untyped", many, dict(WEIGHTED, x="sector,x1"), ("sector", "text")
    nominal = {"measurement_level": {"sector": "nominal"}}
    yield "many-levels", many, dict(WEIGHTED, x="sector,x1", labels=nominal), ("sector", "group rare levels")
    yield "alias", survey.assign(double=2 * survey.x1 + 1), dict(WEIGHTED, x="x1,double"), ("double", "x1")
    yield "separated", survey.assign(x1=2 * survey.chosen - 1), WEIGHTED, ("x1", "separat")
    yield "binary", survey.assign(chosen=survey.chosen.mask(survey.index == 0, 2)), WEIGHTED, ("chosen",)
    yield "fraction", survey.assign(visits=survey.visits + 0.1), dict(WEIGHTED, model_type="poisson", y="visits"), ("visits",)
    rare = survey.psu == survey.psu.iloc[0]
    draw = survey.assign(rare=rare.astype(int), bad_draw=survey.weight.mask(rare, 0))
    draw.loc[rare, "chosen"] = [1, 0, 1, 0, 1]
    yield "replicate", draw, dict(WEIGHTED, x="x1,rare", survey_replicate_type="provided",
                                  survey_replicate_weights=["rw1", "bad_draw", "rw2"]), ("bad_draw", "rare")
    yield "intercept", survey.rename(columns={"x1": "Intercept"}), dict(model_type="logit", x="Intercept,x2", y="chosen"), ()
    yield "const", ordered.rename(columns={"x": "const"}), dict(ORDERED, x="const,z",
        model_type="multinomial_logit"), ("const", "rename")
    yield "cut", ordered.rename(columns={"x": "1/2"}), dict(ORDERED, x="1/2,z"), ()
    yield "collinear", ordered.assign(twice=2*ordered.x), dict(ORDERED, x="x,z,twice"), ("twice", "collinear")
    yield "labels", ordered.assign(rating=ordered.three.map("{:02}".format)), dict(ORDERED, y="rating"), ("outcome_order",)
    yield "optimum", ordered.assign(x=ordered.x + 2**46), ORDERED, ("optimum", "center")
    yield "bad-limit", ordered, dict(ORDERED, model_options={"maxiter": 1, "optimizer": "lbfgs"}), ("maxiter", "50", "5000")
    yield "unknown-mode", survey, dict(WEIGHTED, mode="unknown"), ("mode", "auto", "explicit", "import")
    yield "unknown-field", survey, dict(WEIGHTED, extra_input="unit"), ("extra_input",)


def check_values(name, packet, result):
    result["terms"] = list(packet["coefficients"])
    if name == "intercept":
        assert result["terms"] == ["Intercept", "intercept", "x2"]
        return
    if name == "cut":
        assert {"1_2", "1/2", "2/3", "z"} == set(result["terms"])
    if "survey_design" in packet:
        result["x1"] = packet["coefficients"]["x1"]
        result["df"] = packet["survey_design"]["inference_degf"]
        source = FIXTURES / "survey/glm-checked-stata.txt"
        case, family = ("equal", "logit") if name == "equal" else ("full", name)
        fields = ("estimate", "std_error", "p_value", "ci_lower", "ci_upper")
        rows = [line.split() for line in source.read_text().splitlines() if line.startswith(f"{case} {family} ")]
        assert len(rows) == len(result["terms"]) == 3
        for term, row in zip(result["terms"], rows, strict=True):
            assert result["df"] == float(row[3]) == 8
            got = [packet["coefficients"][term][k] for k in fields]
            np.testing.assert_allclose(got, np.array(row[4:], float), rtol=1e-10, atol=0)
    else:
        fields = ("llf", "llnull", "llr", "llr_pvalue", "aic", "bic", "pseudo_r2")
        result["likelihood"] = {k: packet[k] for k in fields}
        prefix = "five probit " if name == "ordered5" else "three logit "
        for program in ("r", "stata"):
            source = FIXTURES / f"ordered_cut_points/likelihood-{program}.txt"
            row, = (line.split() for line in source.read_text().splitlines() if line.startswith(prefix))
            np.testing.assert_allclose(list(result["likelihood"].values()), np.array(row[2:9], float), rtol=1e-11, atol=0)


def exercise(client, folder, name, frame, options):
    response = client.post("/projects", json={"parent": str(folder), "name": "Synthetic-" + name})
    project = Path(response.raise_for_status().json()["project_root"])
    assert project.parent == folder
    form = {k: v if isinstance(v, str) else json.dumps(v) for k, v in options.items()}
    reply = client.post("/runs", data={"project_root": str(project), "mode": "auto", **form},
                        files={"file": ("synthetic.csv", frame.to_csv(index=False).encode(), "text/csv")})
    if reply.status_code == 422:
        return dict(status="422", reason=str(reply.json()["detail"]))
    run_id = reply.raise_for_status().json()["run_id"]
    params = {"project_root": str(project)}
    limit = time.monotonic() + 60
    while (state := client.get(f"/runs/{run_id}", params=params).raise_for_status().json()["status"]) in ("running", "queued"):
        if time.monotonic() > limit:
            raise TimeoutError(name)
        time.sleep(.1)
    run = project / "runs" / run_id
    issues = json.loads((run / "errors.json").read_text())["issues"]
    url = f"http://127.0.0.1:5273/runs/{run_id}?" + urlencode(params)
    result = dict(status=state, url=url, reason=" ".join(i.get("message", "") for i in issues))
    if state == "completed":
        if name == "optional-prediction":
            assert not (run / "prediction_results").exists()
            assert all(k in result["reason"] for k in ("prediction_data_structure", "prediction_cv_folds", "prediction_model_type"))
        packets = (json.loads(f.read_text()) for f in (run / "model_results").glob("*.json"))
        packet = next(p for p in packets if p.get("coefficients"))
        check_values(name, packet, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preview")
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    parent = (ROOT / "local/test-evidence" / args.preview).resolve()
    if parent.parent != ROOT / "local/test-evidence" or not (parent / "state").is_dir():
        parser.error("Start a named local preview first.")
    os.umask(0o077)
    folder = Path(tempfile.mkdtemp(dir=parent, prefix="checks-"))
    print(folder.relative_to(ROOT), flush=True)
    failures = set(args.names)
    with httpx.Client(base_url="http://127.0.0.1:8072", trust_env=False, timeout=60) as client, (
        folder / "manifest.jsonl"
    ).open("x") as stream:
        for name, frame, options, expected in cases():
            if args.names and name not in args.names:
                continue
            result = exercise(client, folder, name, frame, options)
            reason = result["reason"].casefold()
            valid = (result["status"] in ("422", "blocked", "failed") and all(w.casefold() in reason for w in expected)
                     if expected else result["status"] == "completed" and bool(result.get("terms")))
            print(json.dumps({"case": name, "verified": valid, **result}), file=stream, flush=True)
            if valid:
                failures.discard(name)
            else:
                failures.add(name)
            print(name, result["status"], "OK" if valid else result["reason"][:350], flush=True)
    if failures:
        raise SystemExit(f"Check the saved evidence for {sorted(failures)}")


if __name__ == "__main__":
    main()
