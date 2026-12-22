"""Loop 2A.5 — materialized MICE imputation cache + identity trace.

Identity reuse (node_hash) + the one real day-1 compute-skip (MICE). Byte-identical
oracle: the cached imputed_dataset.parquet must equal the recomputed one, and the
fitted coefficients must match (proving the cache is faithful, not just present)."""
import json
from pathlib import Path

import pytest

from workbench.orchestrator import run_workflow
from workbench.projects import create_project

FIX = Path(__file__).parent / "fixtures"


def _run(project_root, src, **extra):
    r = run_workflow(project_root, [src], mode="auto", y="wage",
                     x=["education", "experience"], model_type="ols", **extra)
    return project_root / "runs" / r["run_id"]


def _trace(run_root):
    return {t["stage"]: t["status"]
            for t in json.loads((run_root / "incremental_trace.json").read_text())}


def _coefs(run_root):
    out = {}
    for p in sorted((run_root / "model_results").glob("*.json")):
        m = json.loads(p.read_text())
        out[p.name] = {
            k: (v.get("estimate") if isinstance(v, dict) else v)
            for k, v in m.get("coefficients", {}).items()
        }
    return out


def _imputed_bytes(run_root):
    return (run_root / "processed" / "imputed_dataset.parquet").read_bytes()


def test_mice_hit_reused_and_run_dir_complete(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    project = create_project(tmp_path, "demo")
    (project.root / "config.yml").write_text(
        "imputation_method: mice\nimputation_m: 1\n", encoding="utf-8"
    )
    src = FIX / "forest_min_missing.csv"

    read_bytes = Path.read_bytes

    def read_other_files(path):
        assert path.name != "imputed_dataset.parquet", "Restore the cached file directly without Python bytes"
        return read_bytes(path)

    with monkeypatch.context() as guard:
        guard.setattr(Path, "read_bytes", read_other_files)
        r1 = _run(project.root, src, imputation={"method": "mice"})
        r2 = _run(project.root, src, imputation={"method": "mice"})

    assert _trace(r1)["imputation"] == "miss_executed"
    assert _trace(r2)["imputation"] == "hit_reused"  # MICE truly skipped

    # G2: cache-hit child run dir still has the run-relative artifacts.
    assert (r2 / "processed" / "imputed_dataset.parquet").exists()
    assert list((r2 / "model_results").glob("*.json"))
    assert (r2 / "reports" / "report.html").exists()

    # Byte-identical: restored imputed frame == computed; fitted coefs match.
    assert _imputed_bytes(r1) == _imputed_bytes(r2)
    assert _coefs(r1) == _coefs(r2)
    for name in ("mice_summary", "mice_decisions"):
        path = Path("imputation") / f"{name}.json"
        assert read_bytes(r2 / path) == read_bytes(r1 / path), "Recover all imputation provenance together"

    def outputs(run):
        records = json.loads((run / "artifacts_index.json").read_text())["artifacts"]
        return [record for record in records if record["step"] == "imputation"]

    assert len(outputs(r1)) == 4 and outputs(r1) == outputs(r2)
    cached, = (project.root / "data/node_results").glob("*/artifacts/imputed_dataset.parquet")
    assert len({p.stat().st_ino for p in (cached, r1 / "processed" / cached.name, r2 / "processed" / cached.name)}) == 3


@pytest.mark.parametrize("change", ["selector", "missing"])
def test_changed_imputation_inputs_never_reuse_an_unrelated_frame(tmp_path, monkeypatch, change):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    root = create_project(tmp_path, "demo").root
    src = FIX / "forest_min_missing.csv"
    request = {"method": "mice", "m": 1}
    _run(root, src, imputation=request)

    def changed():
        args = dict(y="wage", x=["education", "experience"], mode="auto", model_type="ols", imputation=request)
        if change == "selector":
            args["x"] = ["experience"]
        else:
            args["labels"] = {"user_missing_values": {"education": [11]}}
        result = run_workflow(root, [src], **args)
        assert result["status"] == "completed"
        return root / "runs" / result["run_id"]

    candidate = changed()
    monkeypatch.setenv("WORKBENCH_FORCE_FULL_RECOMPUTE", "1")
    reference = changed()
    assert _coefs(reference) and _coefs(candidate) == _coefs(reference), "Bind MICE to the selected columns and declared missing values"
    assert _imputed_bytes(candidate) == _imputed_bytes(reference)
    assert _trace(candidate)["imputation"] != "hit_reused"


def test_identity_only_marker_is_not_a_completed_imputation(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    root = create_project(tmp_path, "demo").root
    src = FIX / "forest_min.csv"
    runs = [_run(root, src, imputation={"method": "mice", "m": 1}) for _ in range(2)]
    assert _trace(runs[-1])["imputation"] == "recomputed_same_hash"
    assert _coefs(runs[0]) and _coefs(runs[0]) == _coefs(runs[1])


@pytest.mark.parametrize("bad", ["bytes", "hash", "link", "relabelled"])
def test_cache_corruption_cannot_reach_estimation(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    root = create_project(tmp_path, "demo").root
    src = FIX / "forest_min_missing.csv"
    request = {"method": "mice", "m": 1}
    first = _run(root, src, imputation=request)
    cached, = (root / "data/node_results").glob("*/artifacts/imputed_dataset.parquet")
    if bad == "bytes":
        cached.write_bytes((first / "processed/cleaned_dataset.parquet").read_bytes())
    elif bad == "link":
        cached.unlink()
        cached.symlink_to(first / "processed" / cached.name)
    elif bad == "relabelled":
        import hashlib
        payload = (first / "processed/cleaned_dataset.parquet").read_bytes()
        meta = cached.parents[1] / "meta.json"
        wrong = json.loads(meta.read_text())
        cached.write_bytes(payload)
        wrong["sha256"]["imputed_dataset"] = hashlib.sha256(payload).hexdigest()
        meta.write_text(json.dumps(wrong))
    else:
        meta = cached.parents[1] / "meta.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "node_hash": "unrelated"}))
    with pytest.raises(ValueError, match="IMPUTATION_CACHE_INVALID|Invalid node"):
        _run(root, src, imputation=request)
    failed, = set((root / "runs").glob("*/run_manifest.json")) - {first / "run_manifest.json"}
    assert json.loads(failed.read_text())["status"] == "failed"
    assert not list(failed.parent.glob("model_results/*.json"))


def test_force_full_matches_cache_hit(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    project = create_project(tmp_path, "demo")
    (project.root / "config.yml").write_text(
        "imputation_method: mice\nimputation_m: 1\n", encoding="utf-8"
    )
    src = FIX / "forest_min_missing.csv"

    r1 = _run(project.root, src, imputation={"method": "mice"})        # miss → materialize
    monkeypatch.setenv("WORKBENCH_FORCE_FULL_RECOMPUTE", "1")
    r3 = _run(project.root, src, imputation={"method": "mice"})        # forced recompute

    assert _trace(r3)["imputation"] in ("miss_executed", "recomputed_same_hash")
    assert _imputed_bytes(r1) == _imputed_bytes(r3)
    assert _coefs(r1) == _coefs(r3)


def test_no_mice_identity_reuse(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    project = create_project(tmp_path, "demo")
    src = FIX / "forest_min.csv"

    _run(project.root, src)
    r2 = _run(project.root, src)
    t2 = _trace(r2)
    for stage in ("source", "cleaning", "estimation", "report"):
        assert t2[stage] == "recomputed_same_hash", (stage, t2)
