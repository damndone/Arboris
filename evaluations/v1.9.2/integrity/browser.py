"""Prepare labelled synthetic runs on the offline main-line preview for manual browser checks."""

import argparse
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

import httpx
import numpy as np
import pandas as pd

from test_v192_cs_event_time import check_sensitivity_identity, cohort, unavailable


def create(client, folder, name):
    project = Path(client.post("/projects", json={"parent": str(folder), "name": "Synthetic-" + name})
                   .raise_for_status().json()["project_root"])
    assert project.parent == folder
    return {"project_root": str(project)}


def completed(client, params, response):
    run_id = response.raise_for_status().json()["run_id"]
    start = time.monotonic()
    while True:
        state = client.get("/runs/" + run_id, params=params).raise_for_status().json()
        if time.monotonic() - start > 30:
            raise TimeoutError(run_id)
        if state["status"] not in ("queued", "running"):
            assert state["status"] == "completed", state["status"]
            return run_id
        time.sleep(.1)


def fit(client, params, frame, name, y="y", x="x", model="ols", **settings):
    data = dict(params, mode="auto", model_type=model, y=y, x=x, **settings)
    raw = frame.to_csv(index=False).encode()
    request = client.post("/runs", data=data, files={"file": (name + ".csv", raw, "text/csv")})
    return completed(client, params, request)


def merged(client, params, frame):
    ids = frame.rowid.to_numpy()[::2]
    right = pd.DataFrame(dict(rowid=ids, parcel=2**53 + 1 + ids, z=np.sin(ids), v=np.cos(ids)))
    a = fit(client, params, frame, "a")
    b = fit(client, params, right, "b", "z", "v")
    spec = dict(source_run_id=a, source_node_id="stage:raw", source_artifact_id="raw_a.csv",
                operation="merge", parameters={"keys": ["rowid"]}, secondary_run_id=b,
                secondary_node_id="stage:raw", secondary_artifact_id="raw_b.csv")
    path = "/data-operations/transform/"
    preview = client.post(path + "preview", params=params, json=spec).raise_for_status().json()["preview"]
    assert preview["row_count_after"] == len(frame)
    spec["preview_fingerprint"] = preview["fingerprint"]
    effect = client.post(path + "confirm", params=params, json=spec).raise_for_status().json()["effect"]
    node = effect["child_node_id"]
    rows = client.get(f"/runs/{a}/datasets/rows", params=dict(params, node_id=node, limit=10))
    first = rows.raise_for_status().json()["rows"]
    assert [str(row["parcel"]) for row in first] == [
        str(2**53 + 1 + i) if i % 2 == 0 else "None" for i in range(10)]
    req = dict(source_run_id=a, source_node_id=node, source_artifact_id=effect["artifact_id"],
               model_type="ols", y="y", x=["x"])
    child = completed(client, params, client.post("/data-operations/model-run", params=params, json=req))
    return a, child


def cases(client, folder):
    n = np.arange(160)
    frame = pd.DataFrame(dict(rowid=n, x=np.sin(n), y=np.cos(n) + np.sin(n)))
    params = create(client, folder, "Merge")
    parent, child = merged(client, params, frame)
    yield "source", params, parent
    yield "export", params, child
    for name in ("gap", "consecutive"):
        source = cohort(1) if name == "gap" else cohort().query("2003 <= year <= 2007")
        params = create(client, folder, name)
        run = fit(client, params, source, name, x="", model="cs_did", entity_col="unit", time_col="year",
                  did_mode="cohort", did_cohort_col="cohort", cs_control_group="never", cs_est_method="dr",
                  cs_base_period="universal" if name == "gap" else "varying", honest_did="true")
        packet = Path(params["project_root"]) / "runs" / run / "cs_did.json"
        result = json.loads(packet.read_bytes())
        check_sensitivity_identity(result)
        if name == "gap":
            unavailable(result, "HONEST_EVENT_TIME_GAP")
        else:
            assert all(result["honest_did"][track]["status"] == "ok" for track in ("rm", "sd"))
        yield name, params, run
    params = create(client, folder, "Recode")
    original = frame.iloc[:96].copy()
    original.insert(0, "token", ["A", "8", None, "1"] * 24)
    original.insert(0, "flag", [True, False] * 48)
    yield "recode", params, fit(client, params, original, "labels")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("name")
    os.umask(0o077)
    root = Path("local/test-evidence").resolve()
    preview = (root / args.parse_args().name).resolve()
    if preview.parent != root or not (preview / "state").is_dir():
        args.error("Start a named main-line preview first.")
    folder = Path(tempfile.mkdtemp(prefix="integrity-", dir=preview))
    print(folder.relative_to(Path.cwd()), flush=True)
    with httpx.Client(base_url="http://127.0.0.1:8072", trust_env=False, timeout=30) as client, (
        folder / "manifest.jsonl"
    ).open("x") as stream:
        for case, params, run in cases(client, folder):
            url = "http://127.0.0.1:5273/runs/" + run + "?" + urlencode(params)
            print(json.dumps(dict(case=case, url=url)), file=stream, flush=True)
            print(case, "completed", flush=True)


if __name__ == "__main__":
    main()
