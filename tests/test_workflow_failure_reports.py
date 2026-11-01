"""A repeated plan reuses its result, and a refusal says what the data has and what would work."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from tests.test_matching_pack import _frame, _policy
from workbench.agent.completion_targets import computed_result
from workbench.agent.p7_pack_adapters.base import P7PackAdapterError, _require_columns
from workbench.agent.p7_pack_adapters.synthetic_power import validate_synthetic_frame_request
from workbench.agent.postestimation_steps import _load_kernel
from workbench.agent.workflow_runtime_parts.datasets import _persist_numeric_derivation
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.data_operations import DataTransformSpecV1, apply_data_transform, preview_data_transform
from workbench.data_operations.frames import _write_frame_artifact
from workbench.engine.packs.matching import estimate_att
from workbench.statistical_exploration import ExplorationSpec, execute_exploration
from workbench.statistical_tests import run_statistical_tests


def test_the_same_reshape_runs_again_from_a_later_plan(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path, pd.DataFrame({"year": [1, 1, 2, 2], "state": [3, 4, 3, 4], "sales": [1.5, 2.5, 3.5, 4.5]})
    )
    spec = DataTransformSpecV1(
        source_run_id=run_id, source_node_id="stage:source", source_artifact_id=artifact_id, operation="reshape",
        parameters={"direction": "long_to_wide", "index": ["year"], "columns": "state", "values": "sales"},
    )
    first = apply_data_transform(project, spec, preview_data_transform(project, spec))
    second = apply_data_transform(project, spec, preview_data_transform(project, spec))
    assert second.child_node_id == first.child_node_id


def test_a_different_result_at_the_same_path_is_still_refused(tmp_path: Path) -> None:
    path = tmp_path / "data.csv"
    _write_frame_artifact(path, pd.DataFrame({"a": [1]}), "csv")
    with pytest.raises(Exception, match="path is occupied"):
        _write_frame_artifact(path, pd.DataFrame({"a": [2]}), "csv")


def _derive(root: Path, workflow_id: str, step_id: str, values: list[int]):
    return _persist_numeric_derivation(
        root=root,
        draft=SimpleNamespace(workflow_id=workflow_id, target={"run_id": "r"}),
        lineage={"artifact_id": "cleaned_dataset", "sha256": "s", "node_ref": "stage:cleaned"},
        frame=pd.DataFrame({"a": values, "b": values}),
        step=SimpleNamespace(
            step_id=step_id, fingerprint="sha256:same",
            spec={"recipes": [{"input_columns": ["a", "b"], "operator": "multiply", "output_name": "c"}]},
        ),
    )


def test_the_same_derivation_from_a_later_plan_is_the_same_result(tmp_path: Path) -> None:
    (tmp_path / "runs" / "r").mkdir(parents=True)
    (tmp_path / "runs" / "r" / "artifacts_index.json").write_text('{"artifacts": []}')
    _derive(tmp_path, "workflow_one", "make", [1, 2])
    _derive(tmp_path, "workflow_two", "other_name", [1, 2])
    recipe = next((tmp_path / "runs" / "r" / "derived" / "workflow_numeric").glob("*/recipe.json"))
    assert json.loads(recipe.read_text())["workflow_id"] == "workflow_one"
    with pytest.raises(Exception, match="occupied"):
        _derive(tmp_path, "workflow_three", "make", [5, 6])


def test_tabulate_counts_within_each_group() -> None:
    frame = pd.DataFrame({"sick": ["y", "y", "n", "n", "n"], "smoker": ["a", "b", "a", "a", "b"]})
    result = execute_exploration(frame, ExplorationSpec(
        operation="tabulate", selected_columns=("sick",), options={"group_by": "smoker"}))
    counts = {group["value"]: {row["value"]: row["count"] for row in group["rows"]} for group in result["groups"]}
    assert counts == {"a": {"y": 1, "n": 2}, "b": {"y": 1, "n": 1}}


def test_matching_policy_refusal_shows_the_whole_policy() -> None:
    with pytest.raises(Exception, match=r'exactly these fields.*"max_probability"'):
        estimate_att(_frame(), **_policy(propensity_policy={"model": "logit", "method": "newton"}))


def test_matching_unmatched_refusal_gives_the_counts() -> None:
    with pytest.raises(Exception, match=r"eligible controls but ratio is 1 \(\d+ treated, \d+ controls, replacement=False, caliper=1e-09"):
        estimate_att(_frame(), **_policy(caliper=1e-9))


def test_a_model_in_another_run_is_named(tmp_path: Path) -> None:
    root = tmp_path
    (root / "here").mkdir()
    fitted = root / "there" / kernel_relative_path("ols_1")
    fitted.parent.mkdir(parents=True)
    fitted.write_text("{}")
    with pytest.raises(Exception, match=r"run here has no model ols_1.*there.*model_run_id"):
        _load_kernel(root / "here", "ols_1")
    with pytest.raises(Exception, match="no run in this project"):
        _load_kernel(root / "here", "ols_2")


def _artifact(kind: str, payload: dict) -> SimpleNamespace:
    return SimpleNamespace(artifact_type=kind, payload=payload)


def test_completed_postestimation_and_named_tests_count_as_results() -> None:
    assert computed_result(None, {}, _artifact(
        "post_estimation", {"schema_version": "workbench.workflow.post-estimation/v1",
                            "result": {"schema_version": "workbench.postestimation.result/v1", "margins": [1]}}))
    assert not computed_result(None, {}, _artifact(
        "post_estimation", {"schema_version": "workbench.workflow.post-estimation/v1", "result": {"contract": "iv-ar.evidence.v1"}}))
    assert computed_result(None, {}, _artifact(
        "statistical_test", {"payload_schema": "workbench.statistical_tests.named-family", "result": {"results": [{"p": 0.1}]}}))
    assert not computed_result(None, {}, _artifact(
        "statistical_test", {"payload_schema": "workbench.statistical_tests.named-family", "result": {"results": []}}))
    assert not computed_result(None, {}, _artifact(
        "post_estimation", {"schema_version": "other", "result": {"margins": [1]}}))


def test_missing_binding_lists_source_columns() -> None:
    with pytest.raises(P7PackAdapterError, match=r"cigsale_3\. Source columns: year, 3, 4"):
        _require_columns(pd.DataFrame({"year": [1], "3": [1.0], "4": [2.0]}), {"outcomes": ["cigsale_3"]})


def test_paired_rows_are_under_evidence() -> None:
    frame = pd.DataFrame({"a": [1.0, 2.0, 3.0, 4.0, 5.0], "b": [2.0, 2.5, 3.5, 4.5, 7.0]})
    results = run_statistical_tests(frame, analysis_columns=["a", "b"], paired_columns=[("a", "b")])
    assert not results["t_tests"]["results"] and results["evidence"]["results"]
