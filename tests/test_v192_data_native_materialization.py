import json
from unittest.mock import Mock

import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from workbench.artifacts import sha256_file
from workbench.data_operations import casts


@pytest.mark.parametrize("batch", [False, True])
def test_n27_cast_confirms_one_decode_and_one_conversion_per_column(tmp_path, monkeypatch, batch):
    frame = pd.DataFrame({"x": [100, 200], "date": ["2024-01-02", None], "keep": [1, 2]})
    project, run, artifact = _source_project(tmp_path, frame)
    ref = dict(source_run_id=run, source_node_id="stage:source", source_artifact_id=artifact)
    if batch:
        spec = casts.DataColumnsCastSpecV1(**ref, casts=(("x", "string"), ("date", "datetime")))
        preview = casts.preview_data_columns_cast(project, spec)
        apply = casts.apply_data_columns_cast
    else:
        spec = casts.DataColumnCastSpecV1(**ref, column="x", target_dtype="string")
        preview = casts.preview_data_column_cast(project, spec)
        apply = casts.apply_data_column_cast
    read = Mock(wraps=casts._read_frame)
    convert = Mock(wraps=casts._convert_strict)
    monkeypatch.setattr(casts, "_read_frame", read)
    monkeypatch.setattr(casts, "_convert_strict", convert)
    effect = apply(project, spec, preview)
    assert read.call_args.kwargs["stream"].closed
    assert read.call_count == 1, "Retain the source decoded for confirmation"
    assert convert.call_count == (2 if batch else 1), "Write the verified strict conversions"
    root = project / "runs" / run
    assert json.loads((root / effect.recipe_path).read_text())["preview"] == preview.to_dict()
    assert sha256_file(root / "data.csv") == preview.source_sha256


def test_n27_reject_rebound_source_after_conversion(tmp_path, monkeypatch):
    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"x": [1, 2]}))
    root = project / "runs" / run
    spec = casts.DataColumnCastSpecV1(run, "stage:source", artifact, "x", "string")
    preview = casts.preview_data_column_cast(project, spec)
    convert = casts._convert_strict

    def rebind(series, target):
        converted = convert(series, target)
        (root / "data.csv").write_text("x\n3\n4\n")
        path = root / "artifacts_index.json"
        index = json.loads(path.read_text())
        index["artifacts"][0]["sha256"] = sha256_file(root / "data.csv")
        path.write_text(json.dumps(index))
        return converted

    monkeypatch.setattr(casts, "_convert_strict", rebind)
    with pytest.raises(casts.DataColumnCastValidationError, match="fingerprint changed"):
        casts.apply_data_column_cast(project, spec, preview)
    assert not (root / "derived").exists()


def test_n28_recipe_reuses_checked_output_and_rejects_missing_results(tmp_path, monkeypatch):
    from tests.test_data_operations_v186 import _recipe
    from workbench.data_operations import recipes

    frame = pd.DataFrame({"x": [0., -0., 3.5], "z": [2., 2., 4.], "nullable": [1., None, 3.]})
    project, run, artifact = _source_project(tmp_path, frame)

    def interaction(column):
        recipe = _recipe(run, artifact, "interaction", inputs=("x", column), output="result",
                         parameters={"left": "x", "right": column})
        return recipes.FeatureRecipeOperationSpecV1(run, "stage:source", artifact, recipe)

    with pytest.raises(casts.DataColumnCastValidationError, match="missing values.*result"):
        recipes.preview_feature_recipe(project, interaction("nullable"))
    spec = interaction("z")
    preview = recipes.preview_feature_recipe(project, spec)
    read = Mock(wraps=recipes._read_frame)
    execute = Mock(wraps=recipes.apply_feature_recipe)
    monkeypatch.setattr(recipes, "_read_frame", read)
    monkeypatch.setattr(recipes, "apply_feature_recipe", execute)
    effect = recipes.apply_feature_recipe_operation(project, spec, preview)
    assert read.call_count == execute.call_count == 1, "Write the output validated during confirmation"
    expected = frame.assign(result=[0., -0., 14.])
    assert (project / "runs" / run / effect.artifact_path).read_text() == expected.to_csv(index=False)


@pytest.mark.parametrize("legacy", [False, True])
def test_n29_transform_reads_each_source_once_and_revalidates_secondary(tmp_path, monkeypatch, legacy):
    from tests.test_data_operation_routes_v186 import _secondary_source
    from workbench.data_operations import transforms

    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"id": [2, 1], "x": ["a", "b"]}))
    _secondary_source(project, "right", pd.DataFrame({"id": [1, 2], "y": [30, 40]}), "right_data")
    right = project / "runs" / "right"
    if legacy:
        path = right / "artifacts_index.json"
        index = json.loads(path.read_text())
        del index["artifacts"][0]["sha256"]
        path.write_text(json.dumps(index))
    spec = transforms.DataTransformSpecV1(
        run, "stage:source", artifact, "merge", {"keys": ["id"], "how": "left"},
        "right", "stage:source", "right_data",
    )
    preview = transforms.preview_data_transform(project, spec)
    read = Mock(wraps=transforms._read_frame)
    execute = transforms._execute_data_transform

    def transform(left, spec, other):
        result = execute(left, spec, other)
        if legacy:
            (right / "data.csv").write_text("id,y\n1,90\n2,95\n")
        return result

    run_transform = Mock(side_effect=transform)
    monkeypatch.setattr(transforms, "_read_frame", read)
    monkeypatch.setattr(transforms, "_execute_data_transform", run_transform)
    root = project / "runs" / run
    if legacy:
        assert preview.secondary_source_sha256 == sha256_file(right / "data.csv")
        with pytest.raises(casts.DataColumnCastValidationError, match="fingerprint changed"):
            transforms.apply_data_transform(project, spec, preview)
        assert not (root / "derived").exists()
    else:
        effect = transforms.apply_data_transform(project, spec, preview)
        assert (root / effect.artifact_path).read_text() == "id,x,y\n2,a,40\n1,b,30\n"
    assert read.call_count == 2 and run_transform.call_count == 1, "Reuse the verified transform output"


@pytest.mark.parametrize("change", ["secondary", "schema"])
def test_legacy_secondary_and_dtype_metadata_are_pinned_between_preview_and_apply(tmp_path, change):
    from tests.test_data_operation_routes_v186 import _secondary_source
    from workbench.data_operations import transforms

    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"x": [1.5]}))
    _secondary_source(project, "right", pd.DataFrame({"x": [16777217]}), "right_data")
    right = project / "runs" / "right"
    index_file = right / "artifacts_index.json"
    index = json.loads(index_file.read_text())
    del index["artifacts"][0]["sha256"]
    index_file.write_text(json.dumps(index))
    spec = transforms.DataTransformSpecV1(
        run, "stage:source", artifact, "append",
        {"schema_policy": "union", "row_growth_policy": {"max_rows": 2}}, "right", "stage:source", "right_data")
    preview = transforms.preview_data_transform(project, spec)
    if change == "secondary":
        (right / "data.csv").write_text("x\n16777218\n")
    else:
        (right / "data.schema.json").write_text(json.dumps({"dtypes": {"x": "float32"}}))
    with pytest.raises(casts.DataColumnCastValidationError, match="stale"):
        transforms.apply_data_transform(project, spec, preview)
    assert not (project / "runs" / run / "derived").exists()


def test_blocked_cast_discards_the_output_but_reports_every_column(tmp_path, monkeypatch):
    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"a": ["bad"], "b": [10], "c": ["?"]}))
    spec = casts.DataColumnsCastSpecV1(run, "stage:source", artifact,
                                      casts=(("a", "numeric"), ("b", "string"), ("c", "datetime")))
    seen = []
    original = casts._preview_cast_item

    def check(source, target, output):
        seen.append(output is not None)
        return original(source, target, output)

    monkeypatch.setattr(casts, "_preview_cast_item", check)
    preview, output, _ = casts._prepare_cast(project, spec, materialize=True)
    assert output is None and seen == [True, False, False]
    assert [item.failure_count for item in preview.items] == [1, 0, 1]


def test_workflow_transform_evaluates_once_and_checks_lineage_before_publishing(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from workbench.agent.workflow_runtime_parts.operations import _persist_data_management_step
    from workbench.data_operations import transforms

    project, run, artifact = _source_project(tmp_path, pd.DataFrame({"x": [2, 4]}))
    root = project / "runs" / run
    arguments = dict(root=project, draft=SimpleNamespace(target={"run_id": run}),
                     step=SimpleNamespace(operation_id="data.subset", spec={"columns": ["x"]}, fingerprint="a" * 64))
    lineage = {"node_ref": "stage:source", "artifact_id": artifact, "sha256": "0" * 64}
    with pytest.raises(casts.DataColumnCastValidationError, match="fingerprint changed"):
        _persist_data_management_step(**arguments, lineage=lineage)
    assert not (root / "derived").exists()
    lineage["sha256"] = sha256_file(root / "data.csv")
    execute = Mock(wraps=transforms._execute_data_transform)
    monkeypatch.setattr(transforms, "_execute_data_transform", execute)
    result = _persist_data_management_step(**arguments, lineage=lineage)
    assert execute.call_count == 1
    assert result.row_counts == {"source": 2, "output": 2}


def test_csv_publication_keeps_exact_utf8_and_never_buffers_the_whole_csv(tmp_path, monkeypatch):
    from workbench.data_operations.frames import _write_frame_artifact

    frame = pd.DataFrame({17: ['a,"b"', "é\n人", None], 4: [1.25, -0., None]})
    expected = frame.to_csv(index=False).encode()
    path = tmp_path / "data.csv"
    write = frame.to_csv

    def stream_only(destination, **options):
        assert hasattr(destination, "write"), "Stream both publication and idempotent comparison"
        return write(destination, **options)

    monkeypatch.setattr(frame, "to_csv", stream_only)
    _write_frame_artifact(path, frame, "csv")
    stamp = path.stat().st_ino
    _write_frame_artifact(path, frame, "csv")
    assert path.stat().st_ino == stamp and path.read_bytes() == expected


def test_recipe_data_and_sidecar_conflicts_leave_existing_files_untouched(tmp_path):
    from workbench.data_operations.frames import write_derived_artifact

    path, schema, recipe = (tmp_path / name for name in ("data.csv", "data.schema.json", "recipe.json"))
    frame = pd.DataFrame({"x": [1]})
    recipe.write_text('{"occupied": true}')
    with pytest.raises(casts.DataColumnCastValidationError, match="recipe path is occupied"):
        write_derived_artifact(path, frame, "csv", recipe, {})
    assert not path.exists() and not schema.exists()
    path.write_text("x\n2\n")
    with pytest.raises(casts.DataColumnCastValidationError, match="artifact path is occupied"):
        write_derived_artifact(path, frame, "csv", recipe, {"occupied": True})
    assert not schema.exists() and path.read_text() == "x\n2\n"
    schema.write_text('{"dtypes":{"x":"float32"}}')
    with pytest.raises(casts.DataColumnCastValidationError, match="schema path is occupied"):
        write_derived_artifact(path, frame, "csv", recipe, {"occupied": True})
    assert schema.read_text() == '{"dtypes":{"x":"float32"}}'


def test_failed_stream_publishes_neither_partial_table_nor_sidecar(tmp_path, monkeypatch):
    from workbench.data_operations.frames import _write_frame_artifact

    frame = pd.DataFrame({"x": [1]})

    def interrupted(stream, **options):
        stream.write(b"partial")
        raise OSError("interrupted")

    monkeypatch.setattr(frame, "to_csv", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        _write_frame_artifact(tmp_path / "data.csv", frame, "csv")
    assert not list(tmp_path.iterdir())
