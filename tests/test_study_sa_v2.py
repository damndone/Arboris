"""The comparison group belongs to the fit, influence, aggregation and inference sample."""
import numpy as np
import pytest

from test_study_sa_oracle import PANELS, panel, oracle
from workbench.econometrics.runner import run_sa_did, run_cs_did
from workbench.engine.did_spec import normalize_did_input
from workbench.engine.sa_attgt import estimate_sa
from workbench.engine.sa_spec import SASpecError


def norm(data):
    return normalize_did_input(data, mode="cohort", entity="id", time="year", y="y", cohort="cohort")


@pytest.mark.parametrize("name", PANELS)
def test_v2_design_cells_cluster_inference_and_aggregation(name):
    data = panel(name)
    expected = oracle(name)
    inputs = norm(data)
    bundle = estimate_sa(inputs, method_version=2)
    got = run_sa_did(inputs, cluster_var=None, method_version=2)
    comparison = bundle.influence_func[bundle.aux["row_cohort"] == 0]
    assert len(comparison) == (100 if name == "mixed" else 30)
    assert np.linalg.norm(comparison) > 0
    np.testing.assert_allclose(bundle.influence_func.mean(axis=0), 0, atol=1e-10)
    assert got["diagnostics"]["always_treated_excluded"] == (50 if name == "mixed" else 0)
    assert got["diagnostics"]["design_rows"] == expected["nobs"]
    assert got["metadata"]["n_units"] == (200 if name == "mixed" else 120)
    cells = {(c["g"], c["event_time"]): c for c in got["att_gt"]}
    keys = list(zip(expected["coef_g"], expected["coef_e"], strict=True))
    assert set(keys) == set(cells)
    np.testing.assert_allclose([cells[k]["att"] for k in keys], expected["coef"], rtol=0, atol=1e-8)
    np.testing.assert_allclose([cells[k]["se"] for k in keys], np.sqrt(np.diag(expected["vcov"])), rtol=0, atol=1e-6)
    simple = got["aggregations"]["simple"]
    if name == "balanced":
        cs = run_cs_did(norm(data), covariates=[], control_group="never", est_method="reg",
                        base_period="universal", anticipation=0, cluster_var=None)["aggregations"]["simple"]
        for field in ("overall", "overall_se"):
            assert simple[field] == pytest.approx(cs[field], abs=1e-10)
    if name == "unbalanced":
        assert simple["overall"] == pytest.approx(1.588948, abs=5e-7)
        assert "cohort-size" in str(simple["interpretation_restrictions"])
    if name == "mixed":
        assert inputs.frame["_did_cohort"].eq(9).any()
        assert simple["overall"] == pytest.approx(expected["att_overall"], abs=1e-8)


def test_v2_keeps_late_comparisons_and_does_not_invent_controls():
    d = panel("mixed").dropna(subset=["cohort"])
    assert estimate_sa(norm(d), method_version=2).aux["n_total"] == 150
    with pytest.raises(SASpecError, match="SA_NO_NEVER_TREATED"):
        estimate_sa(norm(d[d.cohort <= 7]), method_version=2)
    with pytest.raises(SASpecError, match="VERSION"):
        estimate_sa(norm(d), method_version=3)


def _compare_resources():
    import hashlib
    import json
    import resource
    import subprocess
    import sys
    import time
    from pathlib import Path
    from tempfile import mkdtemp

    import perf_host
    from perf_v192_resource_control import paired_interval
    from perf_v192_resource_window import label_sequence
    from test_study_sa_oracle import FIX

    digest = hashlib.sha256((FIX / "panel_balanced.csv").read_bytes()).hexdigest()
    if digest != "cd4a9dae122f0d3d905841471801bd041e053da1d36f7ecac2144abcb60d0add":
        raise RuntimeError("Balanced panel input changed")
    if len(sys.argv) > 1:
        perf_host.require_idle()
        version = {"A": 1, "B": 2}[sys.argv[1]]
        inputs = norm(panel("balanced"))
        started = time.perf_counter()
        for _ in range(20):
            estimate_sa(inputs, method_version=version)
        seconds = (time.perf_counter() - started) / 20
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(json.dumps({"seconds": seconds, "rss_bytes": rss if sys.platform == "darwin" else rss * 1024}))
        return
    subprocess.run([sys.executable, "scripts/storage_guard.py", "--estimate-gb", "0.1"], check=True)
    perf_host.require_idle()
    folder = Path(mkdtemp(prefix="sa-paired-", dir="local"))
    records = {}
    for label in label_sequence("default", 5, 5):
        perf_host.require_idle()
        code, out, err, monitor = perf_host.monitored_worker(
            [sys.executable, "-B", __file__, label[0]], folder / f"{label}.jsonl", timeout=180)
        (folder / f"{label}.json").write_text(json.dumps({"sha256": digest, "monitor": monitor,
            "exit": code, "output": out, "error": err}))
        if code or not monitor["valid"]:
            raise RuntimeError(f"Invalid measurement at {folder}/{label}")
        records[label] = json.loads(out)
    summary = {key: paired_interval([records[f"B{i}"][key] / records[f"A{i}"][key] for i in range(1, 6)])
               for key in ("seconds", "rss_bytes")}
    report = json.dumps({"sha256": digest, "samples": records, "paired": summary}, indent=2)
    (folder / "summary.json").write_text(report)
    print(folder, report)


if __name__ == "__main__":
    _compare_resources()
