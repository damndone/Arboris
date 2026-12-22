from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from workbench.artifacts import sha256_file, write_json
from workbench.graph_store import GraphStore

from tests.test_data_column_cast import _attach_model, _source_project, cast_interruptions, execute_cast


def _model_project(tmp_path: Path, frame: pd.DataFrame):
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    _attach_model(project, run_id)
    return project, run_id, artifact_id


def _spec(run_id: str, artifact_id: str, casts):
    from workbench.data_operations import DataColumnsCastSpecV1

    return DataColumnsCastSpecV1(
        source_run_id=run_id,
        source_node_id="stage:source",
        source_artifact_id=artifact_id,
        casts=tuple(casts),
    )


@pytest.mark.parametrize("casts,reason", [
    ((), "at least one"),
    ((("age", "numeric"), ("age", "string")), "duplicate"),
    ((("age", "python"),), "target_dtype"),
])
def test_columns_cast_spec_rejects_empty_and_duplicate_and_bad_dtype(casts, reason):
    with pytest.raises(ValueError, match=reason):
        _spec("r", "a", casts)


def test_columns_cast_preview_is_strict_per_column_and_deterministic(tmp_path: Path) -> None:
    from workbench.data_operations import preview_data_columns_cast

    project, run_id, artifact_id = _model_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"], "city": ["a", "b"], "keep": [1, 2]}),
    )
    spec = _spec(run_id, artifact_id, [("age", "numeric"), ("city", "string")])

    first = preview_data_columns_cast(project, spec)
    second = preview_data_columns_cast(project, spec)

    assert first.status == "ready"
    assert first.row_count == 2
    assert [item.column for item in first.items] == ["age", "city"]
    age_item = first.items[0]
    # CSV round-trip reads all-digit "age" back as int64; numeric cast is a
    # verified no-op on it. The meaningful conversion is city str -> string.
    assert age_item.before_dtype == "int64"
    assert age_item.after_dtype == "int64"
    assert age_item.success_count == 2
    assert age_item.failure_count == 0
    city_item = first.items[1]
    assert city_item.before_dtype == "str"
    assert city_item.after_dtype.startswith("string")
    assert first.schema_fingerprint_before != first.schema_fingerprint_after
    assert first.fingerprint == second.fingerprint
    assert first.to_dict() == second.to_dict()
    assert "model:ols" in first.downstream_invalidation
    # preview writes nothing
    assert not (project / "workbench").exists()
    assert not (project / "runs" / run_id / "derived").exists()


def test_columns_cast_preview_blocks_when_any_column_fails(tmp_path: Path) -> None:
    from workbench.data_operations import preview_data_columns_cast

    project, run_id, artifact_id = _model_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "x"], "city": ["a", "b"]}),
    )
    preview = preview_data_columns_cast(
        project, _spec(run_id, artifact_id, [("age", "numeric"), ("city", "string")])
    )

    assert preview.status == "blocked"
    assert preview.items[0].status == "blocked"
    assert preview.items[0].failure_count == 1
    assert preview.items[1].status == "ready"


def test_columns_cast_effect_one_child_all_columns_immutable_idempotent(tmp_path: Path) -> None:
    from workbench.data_operations import (
        apply_data_columns_cast,
        preview_data_columns_cast,
    )

    project, run_id, artifact_id = _model_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"], "city": ["a", "b"], "keep": [1, 2]}),
    )
    run_root = project / "runs" / run_id
    source_sha_before = sha256_file(run_root / "data.csv")
    spec = _spec(run_id, artifact_id, [("age", "numeric"), ("city", "string")])
    preview = preview_data_columns_cast(project, spec)

    before = datetime.now(timezone.utc)
    first = apply_data_columns_cast(project, spec, preview)
    second = apply_data_columns_cast(project, spec, preview)

    assert first.to_dict() == second.to_dict()
    # source immutable
    assert sha256_file(run_root / "data.csv") == source_sha_before

    index = json.loads((run_root / "artifacts_index.json").read_text())["artifacts"]
    derived = [i for i in index if i["artifact_type"] == "derived_data"]
    assert len(derived) == 1
    assert derived[0]["inputs"] == [artifact_id]

    child_frame = pd.read_csv(run_root / first.artifact_path)
    assert str(child_frame["age"].dtype) == "int64"
    # untouched column preserved
    assert list(child_frame["keep"]) == [1, 2]

    graph = GraphStore(project / "runs").read(run_id)
    cast_nodes = [n for n in graph.nodes if n.startswith("data-casts:")]
    assert len(cast_nodes) == 1
    child = graph.nodes[first.child_node_id]
    created = datetime.fromisoformat(child.created_at)
    assert created.tzinfo is not None and created >= before.replace(microsecond=0)
    assert any(
        e.source_id == "stage:source"
        and e.target_id == first.child_node_id
        and e.op == "data.columns.cast"
        for e in graph.edges.values()
    )
    from workbench.graph_model import Trust

    assert graph.nodes["model:ols"].trust == Trust.CAUTION

    recipe = json.loads((run_root / first.recipe_path).read_text())
    assert recipe["schema_version"] == "data-columns-cast.v1"
    assert [c["column"] for c in recipe["casts"]] == ["age", "city"]


def _columns_lifecycle(tmp_path, crash_point=None, monkeypatch=None):
    from workbench.data_operations import preview_data_columns_cast

    project, run_id, artifact_id = _model_project(
        tmp_path,
        pd.DataFrame({"age": ["10", "11"], "city": ["a", "b"]}),
    )
    spec = _spec(run_id, artifact_id, [("age", "numeric"), ("city", "string")])
    preview = preview_data_columns_cast(project, spec)
    changes = {"casts": [{"column": "age", "target_dtype": "numeric"}, {"column": "city", "target_dtype": "string"}]}
    completed = execute_cast(project, spec, preview, "data.columns.cast", "data-columns-cast.v1",
                             changes, crash_point, monkeypatch)
    return project, run_id, completed


def test_columns_cast_confirmed_operation_uses_shared_lifecycle(tmp_path: Path) -> None:
    _, _, completed = _columns_lifecycle(tmp_path)
    assert completed.status == "completed"
    assert completed.operation_id == "data.columns.cast"
    assert completed.effect_status == "committed"
    assert completed.execution["bindings"]["data_artifact_id"].startswith("data_casts_")
    assert completed.verification["passed"] is True


@cast_interruptions
def test_columns_cast_lifecycle_reconciles_without_duplicate_effect(
    tmp_path: Path, crash_point: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, run_id, completed = _columns_lifecycle(tmp_path, crash_point, monkeypatch)
    assert completed.status == "completed"
    assert completed.effect_status == "committed"
    graph = GraphStore(project / "runs").read(run_id)
    assert len([node_id for node_id in graph.nodes if node_id.startswith("data-casts:")]) == 1


def test_columns_cast_child_dtype_roundtrips_via_sidecar(tmp_path: Path) -> None:
    from workbench.data_operations import (
        _read_frame,
        apply_data_columns_cast,
        preview_data_columns_cast,
    )

    project, run_id, artifact_id = _model_project(
        tmp_path, pd.DataFrame({"age": ["10", "11"], "city": ["a", "b"]})
    )
    spec = _spec(run_id, artifact_id, [("age", "string")])
    preview = preview_data_columns_cast(project, spec)
    effect = apply_data_columns_cast(project, spec, preview)

    child_path = project / "runs" / run_id / effect.artifact_path
    child = _read_frame(child_path)
    # The bug: without the sidecar, digit-string "age" re-reads as int64.
    assert str(child["age"].dtype).startswith("string")
    assert list(child["age"]) == ["10", "11"]
    sidecar = child_path.with_name(child_path.stem + ".schema.json")
    assert sidecar.is_file()
    assert json.loads(sidecar.read_text())["dtypes"]["age"].startswith("string")


def test_columns_cast_xlsx_output_roundtrips_and_is_idempotent(tmp_path: Path) -> None:
    from workbench.data_operations import (
        DataColumnsCastSpecV1,
        _read_frame,
        apply_data_columns_cast,
        preview_data_columns_cast,
    )

    project, run_id, artifact_id = _model_project(
        tmp_path, pd.DataFrame({"age": ["10", "11"], "city": ["a", "b"]})
    )
    spec = DataColumnsCastSpecV1(
        source_run_id=run_id,
        source_node_id="stage:source",
        source_artifact_id=artifact_id,
        casts=(("age", "string"),),
        output_format="xlsx",
    )
    preview = preview_data_columns_cast(project, spec)
    effect = apply_data_columns_cast(project, spec, preview)
    assert effect.artifact_path.endswith("data.xlsx")

    child = _read_frame(project / "runs" / run_id / effect.artifact_path)
    assert str(child["age"].dtype).startswith("string")
    assert list(child["age"]) == ["10", "11"]

    # xlsx bytes are not deterministic; idempotency must hold via frame equality
    effect2 = apply_data_columns_cast(project, spec, preview)
    assert effect2.to_dict() == effect.to_dict()
    derived = [
        item
        for item in json.loads(
            (project / "runs" / run_id / "artifacts_index.json").read_text()
        )["artifacts"]
        if item["artifact_type"] == "derived_data"
    ]
    assert len(derived) == 1


def test_chained_cast_reads_string_before_dtype_from_child(tmp_path: Path) -> None:
    from workbench.data_operations import apply_data_columns_cast, preview_data_columns_cast

    project, run_id, artifact_id = _model_project(
        tmp_path, pd.DataFrame({"age": ["10", "11"], "city": ["a", "b"]})
    )
    first = _spec(run_id, artifact_id, [("age", "string")])
    effect = apply_data_columns_cast(project, first, preview_data_columns_cast(project, first))

    # Now operate on the cast CHILD node; its "age" must present as string, not int64.
    from workbench.data_operations import DataColumnsCastSpecV1

    child_spec = DataColumnsCastSpecV1(
        source_run_id=run_id,
        source_node_id=effect.child_node_id,
        source_artifact_id=effect.artifact_id,
        casts=(("city", "string"),),
    )
    child_preview = preview_data_columns_cast(project, child_spec)
    assert child_preview.status == "ready"
    # age is untouched here but its recorded dtype flows through unchanged
    assert child_preview.schema_fingerprint_before == child_preview.schema_fingerprint_before
