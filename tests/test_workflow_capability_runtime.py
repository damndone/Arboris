"""Integration guards for the declaration-driven workflow capability seam."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from tests.operation_request_fixtures import write_fixture
from tests.test_data_column_cast import _source_project
from tests.workflow_fixtures import workflow_step
from workbench.agent.workflow import WorkflowExecutionError, compile_workflow
from workbench.agent.workflow_runtime import (
    build_workflow_step_executor,
    collect_post_estimation_results,
)


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "y": [float(index + 1) for index in range(24)],
            "x": [float((index * 3) % 11 + 1) for index in range(24)],
            "z": [float((index * 5) % 13 + 2) for index in range(24)],
        }
    )


def test_source_resolution_reuses_the_frame_that_was_bound_to_the_artifact(tmp_path, monkeypatch):
    from workbench import data_operations
    from workbench.data_operations import casts
    from workbench.statistical_exploration import resolve_statistical_source

    frame = _frame()
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    read = casts._read_frame
    calls = []

    def count(path, *, stream=None):
        calls.append(path)
        return read(path, stream=stream)

    monkeypatch.setattr(casts, "_read_frame", count)
    monkeypatch.setattr(data_operations, "_read_frame", count)
    source, resolved = resolve_statistical_source(
        project, source_run_id=run_id, source_node_id="stage:source", source_artifact_id=artifact_id,
    )
    assert source["source_artifact_id"] == artifact_id
    pd.testing.assert_frame_equal(frame, resolved)
    assert len(calls) == 1


def _compile(project, run_id: str, artifact_id: str, frame: pd.DataFrame, steps: list[dict]):
    return compile_workflow(
        workflow_id="wf-generic-capability-runtime",
        target={"run_id": run_id, "node_ref": "stage:source", "artifact_id": artifact_id},
        preconditions={
            "context_version": "node-operation-context/v1",
            "context_fingerprint": "sha256:generic-capability-runtime",
            "active_head_run_id": run_id,
            "owner_resolution": "single_candidate",
        },
        steps=steps,
        available_columns=list(frame.columns),
    )


def _execute_correlation(tmp_path):
    frame = _frame()
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    step = workflow_step("correlation", "test.correlations", {
        "input_mode": "frame", "column_bindings": {"columns": ["x", "y"]}, "options": {},
    })
    draft = _compile(project, run_id, artifact_id, frame, [step])
    return project, run_id, build_workflow_step_executor(project, draft)(draft.steps[0], {})


def _mice_draft(tmp_path, *, estimate):
    frame = _frame()
    frame.loc[3, "x"] = None
    frame.loc[11, "z"] = None
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    steps = [workflow_step("prepare", "imputation.mice", {
        "input_mode": "frame", "column_bindings": {"columns": ["x", "z"]},
        "options": {"random_seed": 19, "max_iter": 3},
    })]
    if estimate:
        steps.append(workflow_step("estimate", "model.auto", {
            "input_mode": "frame", "column_bindings": {"outcome": "y", "features": ["x"]},
            "options": {}, "source": {"from_step": "prepare", "output": "produced_dataset"},
        }))
    draft = _compile(project, run_id, artifact_id, frame, steps)
    return project, run_id, draft, build_workflow_step_executor(project, draft)


def test_generic_analysis_is_persisted_and_projected_with_replay_evidence(tmp_path) -> None:
    """One generic analysis step remains visible after the workflow returns."""

    project, run_id, result = _execute_correlation(tmp_path)

    assert len(result.artifact_ids) == 1
    artifact_id = result.artifact_ids[0]
    artifact_path = project / "runs" / run_id / "artifacts" / "workflow_capability" / f"{artifact_id}.json"
    envelope = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert envelope["source"]["artifact_id"] == "source_data"
    assert envelope["request"]["operation_id"] == "test.correlations"
    assert envelope["request_fingerprint"].startswith("sha256:")
    assert envelope["result_sha256"]

    projected = collect_post_estimation_results(project, run_id)
    assert len(projected) == 1
    assert projected[0]["operation_id"] == "test.correlations"
    assert projected[0]["source_sha256"] == envelope["source"]["sha256"]
    assert projected[0]["request_fingerprint"] == envelope["request_fingerprint"]


def test_generic_dataset_output_is_resolvable_and_role_checked(tmp_path) -> None:
    """A prepared dataset can feed a model, and its role survives persistence."""

    project, run_id, draft, execute = _mice_draft(tmp_path, estimate=True)
    prepared = execute(draft.steps[0], {})
    estimated = execute(draft.steps[1], {"prepare": prepared})

    binding = prepared.payload["produced_dataset"]
    assert binding["dataset_kind"] == "prepared_data"
    assert binding["artifact_id"] in prepared.artifact_ids
    assert estimated.payload["result"]["selected_model_type"] == "ols"
    projected = collect_post_estimation_results(project, run_id)
    assert [entry["operation_id"] for entry in projected] == ["model.auto"]
    assert projected[0]["source_sha256"] == binding["content_sha256"]


def test_dataset_streams_on_retry_and_registers_its_metadata_atomically(tmp_path, monkeypatch):
    project, run_id, draft, execute = _mice_draft(tmp_path, estimate=False)
    write = pd.DataFrame.to_csv
    destinations = []

    def record(frame, *args, **options):
        destinations.append(bool(args and hasattr(args[0], "write")))
        return write(frame, *args, **options)

    monkeypatch.setattr(pd.DataFrame, "to_csv", record)
    result = execute(draft.steps[0], {})
    assert execute(draft.steps[0], {}).payload == result.payload
    index = project / "runs" / run_id / "artifacts_index.json"
    saved = json.loads(index.read_bytes())
    saved["artifacts"] = [r for r in saved["artifacts"] if r["artifact_id"] != result.artifact_ids[0]]
    next(r for r in saved["artifacts"] if r["artifact_id"] == result.artifact_ids[1])["artifact_id"] = "another"
    write_fixture(index, saved)
    with pytest.raises(WorkflowExecutionError):
        execute(draft.steps[0], {})
    assert json.loads(index.read_bytes()) == saved, "Never register a dataset before its companion passes validation"
    assert len(destinations) == 3 and all(destinations), "Stream CSV to a file or digest on every publication"


@pytest.mark.parametrize("damage", ["file", "digest", "inputs", "recipe"])
def test_completed_table_must_retain_its_registered_companion(tmp_path, damage):
    from workbench.artifacts import artifact_index_transaction, sha256_file
    from workbench.services.workflow import WorkflowExecutor

    if damage == "recipe":
        frame = _frame()
        project, run, table = _source_project(tmp_path, frame)
        draft = _compile(project, run, table, frame, [workflow_step("compute", "statistical.derive_numeric", {
            "recipes": [{"operator": "multiply", "input_columns": ["x", "z"], "output_name": "xz"}]})])
        execute = build_workflow_step_executor(project, draft)
    else:
        project, run, draft, execute = _mice_draft(tmp_path, estimate=False)
    executor = WorkflowExecutor(project)
    state = executor.execute(draft, execute)
    assert state.status == "completed" and executor.execute(draft, execute) == state
    _, key = next(iter(state.steps.values())).artifact_ids
    owner = project / "runs" / run
    with artifact_index_transaction(owner) as index:
        entry = next(row for row in index["artifacts"] if row["artifact_id"] == key)
        if damage == "inputs":
            entry["inputs"] = []
        else:
            path = owner / entry["path"]
            path.write_bytes(path.read_bytes() + b" ")
            if damage == "digest":
                entry["sha256"] = sha256_file(path)
    with pytest.raises(WorkflowExecutionError, match="dataset"):
        executor.execute(draft, execute)


def test_generic_dataset_schema_cannot_be_overwritten_after_replay(tmp_path) -> None:
    """A replay must refuse a changed server-owned dataset schema."""

    project, run_id, draft, execute = _mice_draft(tmp_path, estimate=False)
    execute(draft.steps[0], {})

    schema_path = next((project / "runs" / run_id).rglob("*.schema.json"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["dtypes"]["x"] = "tampered"
    write_fixture(schema_path, schema, encoding="utf-8")

    with pytest.raises(WorkflowExecutionError, match="schema path is occupied"):
        execute(draft.steps[0], {})


def test_generic_capability_failure_is_not_committed(tmp_path) -> None:
    """A blocked adapter leaves no completed artifact for the failed step."""

    frame = _frame()
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    draft = _compile(
        project,
        run_id,
        artifact_id,
        frame,
        [
            workflow_step("bad_resample", "resample.smote", {
                "input_mode": "frame",
                "column_bindings": {"outcome": "y", "features": ["x"]},
                "options": {"random_seed": 19},
            })
        ],
    )

    with pytest.raises(WorkflowExecutionError, match="discrete target"):
        build_workflow_step_executor(project, draft)(draft.steps[0], {})

    assert not list((project / "runs" / run_id / "artifacts").glob("workflow_capability/**"))
    assert collect_post_estimation_results(project, run_id) == []


def test_registered_post_estimation_artifact_is_not_silently_dropped(tmp_path) -> None:
    """A registered evidence record must surface corruption instead of disappearing."""
    frame = _frame()
    project, run_id, _artifact_id = _source_project(tmp_path, frame)
    index_path = project / "runs" / run_id / "artifacts_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["artifacts"].append(
        {
            "artifact_id": "broken_post_estimation",
            "path": "artifacts/p7_analysis/broken.json",
            "artifact_type": "p7_analysis",
            "step": "broken",
        }
    )
    write_fixture(index_path, index, encoding="utf-8")

    with pytest.raises(WorkflowExecutionError, match="registered post-estimation artifact"):
        collect_post_estimation_results(project, run_id)


def test_registered_post_estimation_record_must_be_an_object(tmp_path) -> None:
    """Corrupt registry entries fail as evidence errors, not raw attribute errors."""

    frame = _frame()
    project, run_id, _artifact_id = _source_project(tmp_path, frame)
    index_path = project / "runs" / run_id / "artifacts_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["artifacts"].append("not-an-artifact-record")
    write_fixture(index_path, index, encoding="utf-8")

    with pytest.raises(WorkflowExecutionError, match="record must be an object"):
        collect_post_estimation_results(project, run_id)


def test_post_estimation_projection_rejects_a_malformed_artifact_index(
    tmp_path: Path,
) -> None:
    """A malformed compiler registry becomes a typed evidence error."""

    run_root = tmp_path / "runs" / "run_malformed"
    run_root.mkdir(parents=True)
    (run_root / "artifacts_index.json").write_text("[]", encoding="utf-8")

    with pytest.raises(WorkflowExecutionError, match="artifact index"):
        collect_post_estimation_results(tmp_path, "run_malformed")


def test_post_estimation_projection_rejects_a_changed_registered_file(tmp_path) -> None:
    """A registered result cannot be projected after its file fingerprint changes."""

    project, run_id, result = _execute_correlation(tmp_path)
    index_path = project / "runs" / run_id / "artifacts_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    record = next(item for item in index["artifacts"] if item["artifact_id"] == result.artifact_ids[0])
    artifact_path = project / "runs" / run_id / record["path"]
    artifact_path.write_text(artifact_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    with pytest.raises(WorkflowExecutionError, match="fingerprint"):
        collect_post_estimation_results(project, run_id)


def test_post_estimation_projection_refuses_to_silently_truncate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A bounded projection reports overflow instead of hiding later evidence."""
    from workbench.services import research_history as projection

    records = [
        {"artifact_id": "first", "artifact_type": "post_estimation"},
        {"artifact_id": "second", "artifact_type": "post_estimation"},
    ]
    run_dir = tmp_path / "runs" / "source"
    run_dir.mkdir(parents=True)
    write_fixture(run_dir / "artifacts_index.json", {"artifacts": records}, encoding="utf-8")
    monkeypatch.setattr(
        projection,
        "_read_post_estimation_entry",
        lambda _run_dir, record, *, native_operation, lookup: {
            "artifact_id": record["artifact_id"],
            "run_id": "run",
            "model_run_id": "",
        },
    )

    with pytest.raises(WorkflowExecutionError, match="exceeds projection limit"):
        collect_post_estimation_results(
            root=tmp_path,
            run_id="run",
            limit=1,
        )
