"""Create synthetic runs and verify the API behind the local browser preview.

After main_line.py preview NAME, run from the checkout root with
PYTHONPATH=backend:scripts:tests:. .venv/bin/python -B evaluations/v1.9.2/results/browser.py NAME
Open the manifest URLs on port 5273. For the failure, edit the predictors to keep
only z on the same file. Check the result, table, report and plots on both screens.
Use a private copy of a pre-policy-5 project to inspect the historical review.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

import httpx

from samples import samples
from test_v192_results_interpretation import CASES, data_for_reports


def scenarios():
    frames = data_for_reports(dict(samples()))
    yield "dependent", frames["exact"], "poisson", "visits", ["x", "z"], {}
    yield "reduced", frames["exact"], "poisson", "visits", ["z"], {}
    yield "empty", frames["separate"], "probit", "yes", ["x", "z"], {}
    yield "constant", frames["continuous"], "ols", "amount", ["x", "z"], {}
    yield "cluster", frames["clusters"], "ols", "amount", ["x"], dict(covariance="clustered", entity_col="firm")
    for key in ("poisson", "probit", "rate", "threshold", "simple", "weighted", "logit", "log",
                "ordered", "interaction", "switching"):
        source, model, outcome, terms, extra, _ = CASES[key]
        yield key, frames[source], model, outcome, terms, extra


def validate(name, result, path):
    errors = {"dependent": ("collinear", "x", "z", "remove"), "empty": ("0 complete rows", "x", "z", "missing")}
    if name in errors:
        detail = json.loads((path / "errors.json").read_bytes())["issues"]
        assert result["status"] in ("failed", "blocked")
        assert not any(m.get("coefficients") for m in result["model_results"])
        assert any(all(w in issue["message"].lower() for w in errors[name]) for issue in detail), detail
        return
    assert result["status"] == "completed", result["status"]
    model, = result["model_results"]
    assert model["coefficients"] and "fit_review" not in model
    assert json.loads((path / "run_inputs.json").read_bytes())["form"]["fit_policy_version"] == 5
    if name == "constant":
        assert model["omitted_terms"][0]["variable"] == "x"
    if name in {"probit", "weighted"}:
        assert not model.get("odds_ratios") and model["coefficient_scale"] == "probit_index"
    if name in {"poisson", "rate", "log"}:
        term = "tiny" if name == "log" else "small"
        assert model["irr"][term]["ratio_unit"] == 1
        expected = 4287.695373462348 if name == "rate" else 3903.514125170662
        assert abs(model["bic"] - expected) < 1e-10
    if name in {"threshold", "ordered"}:
        link = "probit" if name == "threshold" else "logistic"
        assert model["model_label"] == f"Ordinal {link} regression"
        assert list(model["coefficient_roles"].values()).count("cut_point") == 2
    if name in {"simple", "interaction", "switching"}:
        assert model["coefficient_roles"] == {"ATT": "aggregate"}
        assert model["aggregate_label"] and model["fit_policy_version"] == 5
        packet = json.loads((path / "model_results" / (model["model_id"] + ".json")).read_bytes())
        assert packet["fit_policy_version"] == 5
    if name in {"rate", "probit"}:
        row, = model["average_derivatives"]
        assert row["target"] == ("probability" if name == "probit" else "rate per unit of exposure")


def exercise(client, folder, projects, name, data, model, y, x, options):
    owner = "effects" if name in {"simple", "interaction", "switching"} else name
    if owner not in projects:
        created = client.post("/projects", json={"parent": str(folder), "name": "Synthetic-" + owner})
        project = Path(created.raise_for_status().json()["project_root"])
        assert project.parent == folder
        projects[owner] = project
    project = projects[owner]
    params = {"project_root": str(project)}
    extra = {k: v if isinstance(v, str) else json.dumps(v) for k, v in options.items()}
    source = folder / (name + ".csv")
    data.to_csv(source, index=False)
    form = dict(params, mode="auto", model_type=model, y=y, x=",".join(x), **extra)
    start = time.monotonic()
    reply = client.post("/runs", data=form, files={"file": (source.name, source.read_bytes(), "text/csv")})
    route = "/runs/" + reply.raise_for_status().json()["run_id"]
    while True:
        result = client.get(route, params=params).raise_for_status().json()
        if time.monotonic() - start > 30:
            raise TimeoutError(name)
        if result["status"] not in ("queued", "running"):
            break
        time.sleep(.1)
    validate(name, result, project / route.lstrip("/"))
    url = "http://127.0.0.1:5273" + route + "?" + urlencode(params)
    return dict(case=name, status=result["status"], url=url, project=project.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("cases", nargs="*")
    args = parser.parse_args()
    os.umask(0o077)
    root = Path("local/test-evidence").resolve()
    preview = (root / args.name).resolve()
    if preview.parent != root or not (preview / "state").is_dir():
        parser.error("Start a named preview first.")
    folder = Path(tempfile.mkdtemp(dir=preview, prefix="results-"))
    print(folder.relative_to(Path.cwd()), flush=True)
    pending = set(args.cases)
    projects = {}
    with httpx.Client(base_url="http://127.0.0.1:8072", trust_env=False, timeout=30) as client, (
        folder / "manifest.jsonl"
    ).open("x") as stream:
        for case in scenarios():
            if args.cases and case[0] not in pending:
                continue
            answer = exercise(client, folder, projects, *case)
            print(json.dumps(answer), file=stream, flush=True)
            print(case[0], answer["status"], flush=True)
            pending.discard(case[0])
    if pending:
        parser.error(f"Unknown scenarios {sorted(pending)}")


if __name__ == "__main__":
    main()
