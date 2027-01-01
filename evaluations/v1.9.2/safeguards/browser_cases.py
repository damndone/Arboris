"""Prepare synthetic local projects with the real HTTP endpoints and no model connection."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

import httpx

from browser import cases, create, fit
from test_v192_event_span import sparse, with_half_period
from test_v192_integer_promotion import _fit_inputs


def projects(client, folder):
    params = create(client, folder, "Missing")
    code = str(2**53 + 1)
    run = fit(client, params, _fit_inputs(), "digits", covariance="robust",
              labels=json.dumps({"user_missing_values": {"x": [code]}}))
    root = Path(params["project_root"]) / "runs" / run
    assert json.loads((root / "model_results/ols_1.json").read_bytes())["nobs"] == 37
    assert json.loads((root / "measurement/user_missing.json").read_bytes())["columns"]["x"]["converted"] == 1
    yield "missing", params, run
    for name, frame in (("Remote", sparse(10**12)), ("Fraction", with_half_period())):
        params = create(client, folder, name)
        run = fit(client, params, frame, name, x="", model="sa_did", entity_col="unit", time_col="year",
                  did_mode="cohort", did_cohort_col="cohort", honest_did="true")
        document = Path(params["project_root"]) / "runs" / run / "sa_did.json"
        tracks = json.loads(document.read_bytes())["honest_did"]
        assert tracks["rm"]["notice"] == tracks["sd"]["notice"]
        assert all(track["status"] == "not_available" and track["event_time_format"] == 2
                   for track in tracks.values())
        yield name.lower(), params, run
    yield from cases(client, folder)


def main():
    args = argparse.ArgumentParser()
    args.add_argument("name")
    os.umask(0o077)
    root = Path("local/test-evidence").resolve()
    preview = (root / args.parse_args().name).resolve()
    if preview.parent != root or not (preview / "state").is_dir():
        args.error("Start a named offline main-line preview first.")
    folder = Path(tempfile.mkdtemp(prefix="safeguards-", dir=preview))
    print(folder.relative_to(Path.cwd()), flush=True)
    with httpx.Client(base_url="http://127.0.0.1:8072", trust_env=False, timeout=30) as client, (
        folder / "manifest.jsonl"
    ).open("x") as stream:
        start = time.monotonic()
        for name, params, run in projects(client, folder):
            url = "http://127.0.0.1:5273/runs/" + run + "?" + urlencode(params)
            print(json.dumps(dict(case=name, url=url)), file=stream, flush=True)
            print(name, "completed", round(time.monotonic() - start, 3), flush=True)
            start = time.monotonic()


if __name__ == "__main__":
    main()
