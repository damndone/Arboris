"""Method selection is independent of engine selection across saved runs."""
import os
from dataclasses import replace
from pathlib import Path
from shutil import copytree

import pytest

from test_run_sa_did import _staggered_csv
from test_v192_engine_versions import _read, _rerun
from workbench.agent.operation_outcome import model_nodes
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.contracts.model.result_envelope import project_result_evidence
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.report_view_model import build_regression_table, coefficient_export_rows
from workbench.services.results_service import read_model_results
from workbench.services.rerun_service import RerunServiceError


PACKET = "model_results/sa_did_1.json"


def _fit(tmp_path):
    root = create_project(tmp_path, "study").root
    src = _staggered_csv(tmp_path)
    import pandas as pd

    data = pd.read_csv(src)
    data.assign(baseline=data.index % 5).to_csv(src, index=False)
    result = run_workflow(root, [src], mode="auto", model_type="sa_did", y="y", x=["baseline"],
                          entity_col="id", time_col="year", did_mode="cohort", did_cohort_col="first_treat")
    return root / "runs" / result["run_id"]


def _verify(root, version):
    raw = _read(root, PACKET)
    public, = read_model_results(root)
    if version == 2:
        assert public["always_treated_excluded"] == _read(root, "sa_did.json")["diagnostics"]["always_treated_excluded"]
    else:
        assert "always_treated_excluded" not in public
    settings = model_nodes(root.parent.parent, root.name)["model:sa_did_1"]
    export, = coefficient_export_rows(build_regression_table([("sa_did_1", raw)]))
    for facts in (public, settings, export, project_result_evidence(raw)):
        assert facts["method_version"] == version
        if version == 1:
            assert "never-treated" in facts["method_notice"]
        else:
            assert "baseline" in facts["method_notice"]
    assert f"Method version {version}" in (root / "reports/report.html").read_text()


def test_new_analysis_discloses_controls_and_keeps_versions_separate(tmp_path):
    root = _fit(tmp_path)
    assert _read(root, "sa_did.json")["metadata"]["method_version"] == 2
    versions = _read(root, "run_inputs.json")["estimation_engine_versions"]["sa_did_1"]
    assert versions["method_version"] == 2 and versions["numerical_engine_version"] == "v1"
    _verify(root, 2)
    _verify(_rerun(root, {}), 2)
    for invalid in ("1", "3", True, 2.0):
        with pytest.raises(RerunServiceError):
            _rerun(root, {"method_version": invalid})


def _same_bytes(root):
    child = _rerun(root, {})
    for result in (PACKET, "sa_did.json"):
        assert (root / result).read_bytes() == (child / result).read_bytes()
        print(root.name, result, "byte-identical")
    _verify(child, 1)


def test_saved_v1_rerun(tmp_path, monkeypatch):
    if baseline := os.environ.get("STUDY_LEGACY_PROJECT"):
        from workbench.events import get_event_manager

        executor = get_event_manager().executor
        submit = executor.submit

        def complete(*args, **kwargs):
            job = submit(*args, **kwargs)
            job.result(timeout=300)
            return job

        monkeypatch.setattr(executor, "submit", complete)
        roots = sorted(copytree(Path(baseline), tmp_path / "original").joinpath("runs").glob("*/sa_did.json"))
        assert len(roots) == 2
        for path in roots:
            _same_bytes(path.parent)
        return
    contract = MODEL_FAMILY_CONTRACTS["sa_did"]
    with monkeypatch.context() as patch:
        patch.setitem(MODEL_FAMILY_CONTRACTS, "sa_did", replace(contract, method_versions=(1,)))
        root = _fit(tmp_path)
    assert "method_version" not in _read(root, PACKET)
    _same_bytes(root)
    _verify(_rerun(root, {"method_version": "2"}), 2)
