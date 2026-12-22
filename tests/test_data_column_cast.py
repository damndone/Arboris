from __future__ import annotations

from tests.operation_request_fixtures import admit_proposal

import json
import asyncio
from pathlib import Path

import pandas as pd
import pytest

from workbench.data_operations import (
    DataColumnCastSpecV1, DataColumnCastValidationError, apply_data_column_cast, preview_data_column_cast,
)
from workbench.artifacts import sha256_file, write_json
from workbench.graph_model import BranchRef, Edge, Graph, Node, NodeKind, Stage, Trust
from workbench.graph_store import GraphStore


def write_source_run(project: Path, run_id: str, frame: pd.DataFrame, artifact_id: str, *,
                     label="Secondary source", summary="secondary source", parents=False,
                     created="2026-07-15T00:00:00+00:00") -> None:
    root = project / "runs" / run_id
    root.mkdir(parents=parents)
    path = root / "data.csv"
    frame.to_csv(path, index=False)
    write_json(
        root / "artifacts_index.json",
        {
            "schema_version": 1,
            "artifacts": [
                {
                    "artifact_id": artifact_id,
                    "path": "data.csv",
                    "artifact_type": "raw_data",
                    "step": "fixture",
                    "sha256": sha256_file(path),
                    "inputs": [],
                }
            ],
        },
    )
    node = Node(
        id="stage:source",
        kind=NodeKind.DATASET_STAGE,
        display_label=label,
        created_at=created,
        parent_stage_id=None,
        branch_id="main",
        payload_ref="data.csv",
        summary=summary,
        stage=Stage.SOURCE,
    )
    GraphStore(project / "runs").write(
        Graph(
            schema_version=3,
            run_id=run_id,
            nodes={node.id: node},
            edges={},
            branches={"main": BranchRef("main", None, (node.id,))},
        )
    )


def _source_project(tmp_path: Path, frame: pd.DataFrame, *, run_id="run_source") -> tuple[Path, str, str]:
    project = tmp_path / "project"
    artifact_id = "source_data"
    write_source_run(project, run_id, frame, artifact_id, label="Source data",
                     summary=f"Source: {len(frame)} rows", parents=True)
    return project, run_id, artifact_id


def _attach_model(project, run_id):
    GraphStore(project / "runs").mutate(
        run_id,
        lambda graph: Graph(
            schema_version=graph.schema_version,
            run_id=graph.run_id,
            nodes={
                **graph.nodes,
                "model:ols": Node(
                    id="model:ols",
                    kind=NodeKind.MODEL,
                    display_label="OLS",
                    created_at="2026-07-15T00:00:00+00:00",
                    parent_stage_id=None,
                    branch_id="main",
                    payload_ref="model.json",
                    stage=Stage.MODEL,
                ),
            },
            edges={
                **graph.edges,
                "edge:model": Edge(
                    id="edge:model",
                    source_id="stage:source",
                    target_id="model:ols",
                    op="fit",
                ),
            },
            branches=graph.branches,
        ),
    )


def _cast_spec(run, artifact, column, dtype):
    return DataColumnCastSpecV1(run, "stage:source", artifact, column, dtype)


def _register_source_node_identity(project: Path, run_id: str) -> None:
    """Make this source fixture addressable through the real typed-node writer."""
    from workbench.data_operations.graph import _ensure_node_index_entry

    root = project / "runs" / run_id
    node = GraphStore(project / "runs").read(run_id).nodes["stage:source"]
    _ensure_node_index_entry(root, child_node_id=node.id,
        node_hash=sha256_file(root / node.payload_ref), artifact_rel=node.payload_ref,
        producing_stage="fixture.source", create_if_missing=True)


def test_column_cast_preview_is_strict_and_deterministic(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame(
            {"observed_at": ["2024-01-01", "2024-01-02", None], "name": ["a", "b", "c"]}
        ),
    )
    spec = _cast_spec(run_id, artifact_id, "observed_at", "datetime")

    first = preview_data_column_cast(project, spec)
    second = preview_data_column_cast(project, spec)

    assert first.status == "ready"
    assert first.failure_count == 0
    assert first.success_count == 2
    assert first.new_missing_count == 0
    assert first.before_dtype == "str"
    assert first.after_dtype.startswith("datetime64[")
    assert first.schema_fingerprint_before != first.schema_fingerprint_after
    assert first.fingerprint == second.fingerprint
    assert first.to_dict() == second.to_dict()
    assert not (project / "workbench").exists()


def test_column_cast_preview_blocks_unparseable_non_null_values(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "not-a-number", None]}),
    )
    preview = preview_data_column_cast(
        project,
        _cast_spec(run_id, artifact_id, "age", "numeric"),
    )

    assert preview.status == "blocked"
    assert preview.failure_count == 1
    assert preview.success_count == 1
    assert preview.new_missing_count == 1
    assert preview.failure_examples == ("not-a-number",)


def test_column_cast_preview_rejects_unknown_column_and_dtype(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"age": [10, 11]}),
    )
    with pytest.raises(DataColumnCastValidationError, match="column"):
        preview_data_column_cast(
            project,
            _cast_spec(run_id, artifact_id, "missing", "numeric"),
        )

    with pytest.raises(ValueError, match="target_dtype"):
        _cast_spec(run_id, artifact_id, "age", "python")


def test_column_cast_effect_is_immutable_provenant_and_idempotent(tmp_path: Path) -> None:
    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"], "name": ["a", "b"]}),
    )
    source_path = project / "runs" / run_id / "data.csv"
    source_bytes = source_path.read_bytes()
    _attach_model(project, run_id)
    spec = _cast_spec(run_id, artifact_id, "age", "numeric")
    preview = preview_data_column_cast(project, spec)

    first = apply_data_column_cast(project, spec, preview)
    second = apply_data_column_cast(project, spec, preview)

    assert first.to_dict() == second.to_dict()
    assert source_path.read_bytes() == source_bytes
    index = json.loads(
        (project / "runs" / run_id / "artifacts_index.json").read_text()
    )
    output_records = [
        item for item in index["artifacts"] if item["artifact_id"] == first.artifact_id
    ]
    assert len(output_records) == 1
    assert output_records[0]["inputs"] == [artifact_id]
    child_frame = pd.read_csv(project / "runs" / run_id / first.artifact_path)
    assert str(child_frame["age"].dtype) == "int64"

    graph = GraphStore(project / "runs").read(run_id)
    assert graph.nodes["stage:source"].payload_ref == "data.csv"
    assert first.child_node_id in graph.nodes
    assert any(
        edge.source_id == "stage:source"
        and edge.target_id == first.child_node_id
        and edge.op == "data.column.cast"
        for edge in graph.edges.values()
    )
    assert graph.nodes["model:ols"].trust == Trust.CAUTION
    assert "rerun_required" in json.dumps(graph.nodes["model:ols"].annotations)


def execute_cast(project, spec, preview, operation, version, changes, crash_point=None, monkeypatch=None):
    from copy import deepcopy
    from workbench.agent.core import AgentCore
    from workbench.agent.events import AgentEventStream
    from workbench.agent.execution import InjectedOperationCrash
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    from workbench.agent.session import JsonlSessionRepository

    run_id = spec.source_run_id
    repository = JsonlSessionRepository(project / "workbench")
    events = AgentEventStream(project / "workbench")
    repository.create_session("agent_main", chain_id="project", role="main")
    repository.create_session("agent_data", chain_id="chain_data", role="chain")

    class NoopAdapter:
        async def stream(self, request):
            if False:
                yield request

    class CrashOnce:
        triggered = False

        def hit(self, point: str, record) -> None:
            if point == crash_point and not self.triggered:
                self.triggered = True
                raise InjectedOperationCrash(point)

    agent = AgentCore(repository, events, NoopAdapter(), session_id="agent_data")
    options = {} if crash_point is None else {"failpoint": CrashOnce()}
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="agent_main", **options)
    orchestrator.register_chain("chain_data", "agent_data", agent)
    proposal = admit_proposal(
        orchestrator, chain_id="chain_data", operation_id=operation,
        target={"run_id": run_id, "node_ref": spec.source_node_id, "artifact_id": spec.source_artifact_id,
                **deepcopy(changes)},
        preconditions={"context_version": version, "context_fingerprint": preview.fingerprint,
                       "active_head_run_id": run_id, "owner_resolution": "typed_data_node"},
        changes=changes,
        evidence_refs=["test:preview"],
        expected_effect=["create one child data artifact"],
        risks=["downstream model rerun required"],
    )
    record = orchestrator.confirm_proposal(
        proposal.proposal_id,
        revision=proposal.revision,
        fingerprint=proposal.fingerprint,
        actor_type="human_ui",
        current_context_fingerprint=preview.fingerprint,
        current_active_head_run_id=run_id,
    )

    source_sha_before = sha256_file(project / "runs" / run_id / "data.csv")

    def execute(**options):
        return asyncio.run(orchestrator.execute_confirmed_operation(
            record.record_id, project_root=project, current_context_fingerprint=preview.fingerprint,
            current_active_head_run_id=run_id, **options))

    if crash_point is None:
        return execute()
    with pytest.raises(InjectedOperationCrash):
        execute()
    assert options["failpoint"].triggered, "Exercise the selected interruption before recovery"
    if crash_point == "after_effect_binding":
        from workbench.services import data_effects
        from workbench.operation_approvals import OperationApprovalStore

        bound = orchestrator.operation_store.get(record.record_id)
        OperationApprovalStore(orchestrator.operation_store.root).revoke(bound.execution["approval_id"], actor_type="user")
        monkeypatch.setattr(data_effects, "confirm_cast",
                            lambda *a, **kw: pytest.fail("Verify the bound output without rerunning the cast"))
    completed = execute(allow_recovery=True)
    assert completed.projection_status == "complete"
    assert sha256_file(project / "runs" / run_id / "data.csv") == source_sha_before
    records = json.loads((project / "runs" / run_id / "artifacts_index.json").read_text())["artifacts"]
    source = next(item for item in records if item["artifact_id"] == spec.source_artifact_id)
    assert source["sha256"] == source_sha_before
    assert len([item for item in records if item["artifact_type"] == "derived_data"]) == 1
    return completed


cast_interruptions = pytest.mark.parametrize(
    "crash_point",
    [
        "after_claim",
        "before_child_effect",
        "after_child_effect",
        "after_effect_binding",
        "before_domain_commit",
        "after_domain_commit",
        "before_terminal_reconcile",
    ],
)


def _column_lifecycle(tmp_path, crash_point=None, monkeypatch=None):

    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"], "name": ["a", "b"]}),
    )
    spec = _cast_spec(run_id, artifact_id, "age", "numeric")
    preview = preview_data_column_cast(project, spec)
    changes = {"column": spec.column, "target_dtype": spec.target_dtype}
    completed = execute_cast(project, spec, preview, "data.column.cast", "data-column-cast.v1",
                             changes, crash_point, monkeypatch)
    return project, run_id, completed


def test_column_cast_confirmed_operation_uses_shared_lifecycle(tmp_path: Path) -> None:
    _, _, completed = _column_lifecycle(tmp_path)
    assert completed.status == "completed"
    assert completed.operation_id == "data.column.cast"
    assert completed.effect_status == "committed"
    assert completed.projection_status == "complete"
    assert completed.execution["bindings"]["data_artifact_id"].startswith("data_cast_")
    assert completed.verification["passed"] is True


@cast_interruptions
def test_column_cast_lifecycle_reconciles_without_duplicate_child_effect(
    tmp_path: Path, crash_point: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, run_id, completed = _column_lifecycle(tmp_path, crash_point, monkeypatch)
    assert completed.status == "completed"
    assert completed.effect_status == "committed"
    graph = GraphStore(project / "runs").read(run_id)
    assert len([node_id for node_id in graph.nodes if node_id.startswith("data-cast:")]) == 1


@pytest.mark.parametrize("change", ["duplicate_id", "duplicate_path", "linked_source"])
def test_cast_requires_a_single_registered_source(tmp_path, change):

    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"age": [10, 11]}))
    root = project / "runs" / run
    if change == "linked_source":
        (root / "data.csv").rename(root / "other.csv")
        (root / "data.csv").symlink_to("other.csv")
    else:
        index = root / "artifacts_index.json"
        raw = json.loads(index.read_bytes())
        altered = {"path": "other.csv"} if change == "duplicate_id" else {"artifact_id": "other"}
        raw["artifacts"].append({**raw["artifacts"][0], **altered})
        write_json(index, raw)
    with pytest.raises(DataColumnCastValidationError):
        preview_data_column_cast(project, DataColumnCastSpecV1(run, "stage:source", artifact, "age", "string"))


def test_multiple_raw_snapshots_need_an_explicit_registered_choice(tmp_path):
    from dataclasses import replace
    from workbench.data_operations import (DataColumnCastValidationError, DataColumnsCastSpecV1,
                                           preview_data_columns_cast, resolve_data_column_cast_context)

    project, run, _ = _source_project(tmp_path, pd.DataFrame({"age": [10]}))
    root = project / "runs" / run
    graph_store = GraphStore(project / "runs")
    graph = graph_store.read(run)
    source = replace(graph.nodes["stage:source"], payload_ref=None)
    graph_store.write(replace(graph, nodes={source.id: source}))
    records = []
    (root / "raw_snapshot").mkdir()
    for name in ["first", "second"]:
        path = root / "raw_snapshot" / f"{name}.csv"
        path.write_text(f"{name}\n10\n")
        records.append(dict(artifact_id=name, path=path.relative_to(root).as_posix(), artifact_type="raw_data",
                            step="ingestion", inputs=[], sha256=sha256_file(path)))
    write_json(root / "artifacts_index.json", dict(artifacts=records))
    with pytest.raises(DataColumnCastValidationError):
        resolve_data_column_cast_context(project, source_run_id=run, source_node_id=source.id)
    spec = DataColumnsCastSpecV1(run, source.id, "second", iter([("second", "numeric")]))
    assert preview_data_columns_cast(project, spec).items[0].column == "second"
    with pytest.raises(DataColumnCastValidationError):
        preview_data_columns_cast(project, replace(spec, source_artifact_id="unregistered"))


def test_recheck_model_source_after_selecting_the_kernel_path(tmp_path, monkeypatch):
    from workbench.data_operations import casts
    from workbench.research_contracts import workflow_compilation

    path = tmp_path / "source.csv"
    path.write_text("x\n1\n")
    digest = sha256_file(path)
    with workflow_compilation():
        assert casts.verified_model_input(path, digest) == (digest, None)
        inspect = casts.source_generation

        def replace_after_inspection(path, schema):
            before = inspect(path, schema)
            path.write_text("x\n2\n")
            return before

        monkeypatch.setattr(casts, "source_generation", replace_after_inspection)
        with pytest.raises(casts.DataColumnCastValidationError, match="fingerprint changed"):
            casts.verified_model_input(path, digest)


def test_cast_conversion_follows_one_confirmation_and_rechecks_the_input(tmp_path):
    from workbench.data_operations.casts import cast_confirmation, confirm_cast

    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"age": [10, 11]}))
    spec = DataColumnCastSpecV1(run, "stage:source", artifact, "age", "string")
    root = project / "runs" / run

    async def confirm():
        async with cast_confirmation():
            review = preview_data_column_cast(project, spec)
            async with cast_confirmation():
                assert preview_data_column_cast(project, spec) is not review
            assert preview_data_column_cast(project, spec) is review
            (root / "data.schema.json").write_text('{"dtypes":{"age":"string"}}')
            with pytest.raises(DataColumnCastValidationError, match="fingerprint changed"):
                confirm_cast(project, spec, review.fingerprint)
        assert not (root / "derived").exists()
        assert preview_data_column_cast(project, spec).fingerprint != review.fingerprint

    asyncio.run(confirm())


def test_column_cast_child_created_at_is_real_and_node_index_updates(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from workbench.lineage.node_index import NODE_INDEX_FILENAME

    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"], "name": ["a", "b"]}),
    )
    run_root = project / "runs" / run_id
    write_json(
        run_root / NODE_INDEX_FILENAME,
        {
            "stage:source": {
                "node_hash": "a" * 64,
                "producing_stage": "cleaning",
                "cas_ref": {"node_hash": "a" * 64, "artifact": "data.csv"},
            }
        },
    )
    spec = _cast_spec(run_id, artifact_id, "age", "numeric")
    preview = preview_data_column_cast(project, spec)

    before = datetime.now(timezone.utc)
    first = apply_data_column_cast(project, spec, preview)
    index_after_first = json.loads((run_root / NODE_INDEX_FILENAME).read_text())
    second = apply_data_column_cast(project, spec, preview)

    graph = GraphStore(project / "runs").read(run_id)
    child = graph.nodes[first.child_node_id]
    created = datetime.fromisoformat(child.created_at)
    assert created.tzinfo is not None
    assert created >= before.replace(microsecond=0)
    assert child.created_at != "2026-07-15T00:00:00+00:00"

    derived_sha = sha256_file(run_root / first.artifact_path)
    index = json.loads((run_root / NODE_INDEX_FILENAME).read_text())
    assert index["stage:source"]["node_hash"] == "a" * 64
    entry = index[first.child_node_id]
    assert entry["node_hash"] == derived_sha
    assert entry["producing_stage"] == "data.column.cast"
    assert entry["cas_ref"] == {"node_hash": derived_sha, "artifact": first.artifact_path}
    assert index == index_after_first
    assert second.to_dict() == first.to_dict()


def test_column_cast_leaves_legacy_runs_without_node_index(tmp_path: Path) -> None:
    from workbench.lineage.node_index import NODE_INDEX_FILENAME

    project, run_id, artifact_id = _source_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"]}),
    )
    spec = _cast_spec(run_id, artifact_id, "age", "numeric")
    preview = preview_data_column_cast(project, spec)

    apply_data_column_cast(project, spec, preview)

    assert not (project / "runs" / run_id / NODE_INDEX_FILENAME).exists()
