import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from test_script_export_lineage_builder import finished
from workbench.api import app
from workbench.data_operation_registry import get_data_operation
from workbench.data_operations import DataTransformSpecV1, apply_data_transform, preview_data_transform
from workbench.data_operations.common import with_exact_targets
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.data_export import export_dataset, preview_export
from workbench.statistical_exploration_compute import _apply_filters, execute_exploration
from workbench.statistical_exploration_spec import ExplorationSpec, FilterSpec


WIDE = 2**53 + 1


@pytest.mark.parametrize("value", [WIDE, -WIDE, 2**64 - 1, -(2**63)])
def test_every_comparison_uses_the_written_boundary(value):
    kind = "UInt64" if value > 2**63 - 1 else "Int64"
    other = value - 1 if value > 0 else value + 1
    frame = pd.DataFrame({"id": pd.array([value, other, None], dtype=kind), "row": range(3)})
    token = f"{value}0e-1"
    a, b = sorted([token, str(other) + ".0"], key=lambda x: x == token if value > 0 else x != token)
    for op, argument, expected in [
        ("eq", token, [0]), ("ne", token, [1]), ("gt", a, [int(value < 0)]), ("lt", b, [int(value > 0)]),
        ("ge", b, [int(value < 0)]), ("le", a, [int(value > 0)]), ("between", [a, b], [0, 1]),
        ("in", [token], [0]), ("not_in", [token], [1]),
    ]:
        options = {"filters": [{"column": "id", "op": op, "value": argument}]}
        assert get_data_operation("subset").run(frame, options).row.tolist() == expected
        operator = {"ne": "neq", "le": "lte", "ge": "gte"}.get(op, op)
        assert _apply_filters(frame, (FilterSpec("id", operator, argument),)).row.tolist() == expected
    assert with_exact_targets(frame, options)["filters"][0]["value"] == [value]


def test_text_fill_and_old_operations_are_distinct_from_new_numeric_values():
    typed = pd.DataFrame({"id": pd.array([WIDE - 1, None], dtype="Int64")})
    text = pd.DataFrame({"id": pd.Series(["7", None], dtype="string")})
    fill = get_data_operation("fill_missing")
    item = {"column": "id", "strategy": "constant", "value": "9.007199254740993e15"}
    recipe = {"strategies": [item]}
    assert fill.run(typed, recipe).id.tolist() == [WIDE - 1, WIDE]
    assert fill.run(text, recipe).id.tolist() == ["7", item["value"]]
    assert with_exact_targets(typed, recipe)["strategies"][0]["value"] == WIDE
    for v in ("v1", "v2"):
        with pytest.raises(ValueError):
            fill.run(typed, recipe, version=v)
    old = get_data_operation("subset")
    target = {"filters": [{"column": "id", "op": "eq", "value": str(WIDE - 1) + ".00"}]}
    with pytest.raises(ValueError):
        old.run(typed, target, version="v1")
    assert len(old.run(typed, target)) == 1
    assert old.run(typed, {"equals": {"id": str(WIDE - 1) + ".00"}}).id.tolist() == [WIDE - 1]
    assert old.run(text, {"equals": {"id": "007"}}).empty


@pytest.mark.parametrize("bad", ["1e-400", "9007199254740992.1", "1.0000000000000001", "1e1000000000", "0xff"])
def test_numeric_tokens_cannot_round_onto_a_stored_value(bad):
    for s in (pd.Series([0, 1, WIDE - 1]), pd.Series([0.0, 1.0, float(WIDE)])):
        with pytest.raises(ValueError, match="parcel.*(exact|number|rescale)"):
            get_data_operation("subset").run(s.to_frame("parcel"), {
                "filters": [{"column": "parcel", "op": "ge", "value": bad}]})


def test_malformed_comparisons_explain_the_type_without_disclosing_the_condition():
    with pytest.raises(ValueError, match="does not compare with the type of column 'units'.*exact") as error:
        get_data_operation("subset").run(pd.DataFrame({"units": [4]}), {
            "filters": [{"column": "units", "op": "ge", "value": "secret"}]})
    assert "secret" not in str(error.value)


def test_exploration_seals_the_filter_rule_and_reopens_old_samples_as_recorded():
    frame = pd.DataFrame({"id": [WIDE - 1, WIDE], "y": [3, 4]})
    spec = ExplorationSpec("summarize", ("y",), (FilterSpec("id", "eq", f"{WIDE}.0"),))
    saved = spec.to_dict()
    assert saved["predicate_version"] == 2
    assert execute_exploration(frame, ExplorationSpec.from_dict(saved))["filtered_row_count"] == 1
    saved.pop("predicate_version")
    old = ExplorationSpec.from_dict(saved)
    assert old.to_dict() == saved
    assert execute_exploration(frame, old)["filtered_row_count"] == 0
    with pytest.raises(ValueError, match="version"):
        ExplorationSpec.from_dict({**saved, "predicate_version": 10})


@pytest.mark.parametrize("dtype, value", [("Int8", "128"), ("UInt64", "-1"), ("Int64", ".5"), ("float64", str(WIDE))])
def test_fill_never_wraps_or_rounds(dtype, value):
    frame = pd.DataFrame({"key": pd.array([0, None], dtype=dtype)})
    with pytest.raises(ValueError, match="key.*(integer|exact|round)"):
        get_data_operation("fill_missing").run(frame, {
            "strategies": [{"column": "key", "strategy": "constant", "value": value}]})


def test_validate_bounds_on_their_numeric_scale_before_and_after_binding():
    subset = get_data_operation("subset")
    frame = pd.DataFrame({"id": [1, WIDE, 10**16]})
    for bounds in ([1, f"{WIDE}.0"], [str(WIDE), "1e16"]):
        options = {"filters": [{"column": "id", "op": "between", "value": bounds}]}
        subset.validate(options)
        assert subset.run(frame, options).id.tolist() == ([1, WIDE] if bounds[0] == 1 else [WIDE, 10**16])
        with pytest.raises(ValueError, match="lower bound"):
            subset.validate({"filters": [{"column": "id", "op": "between", "value": bounds[::-1]}]})


def test_model_export_and_preview_use_the_same_identities(tmp_path):
    root = create_project(tmp_path, "groups").root
    i = np.arange(60)
    x = i % 30 - 14.5
    frame = pd.DataFrame({"idx": i, "parcel": WIDE - 1 + i // 30, "code": ["007", "7", "A"] * 20,
                          "x": x, "y": 2 + x * np.where(i < 30, -3, 3) + 0.01 * x**2})
    src = tmp_path / "ids.csv"
    frame.to_csv(src, index=False)
    run = run_workflow(root, [src], mode="explicit", model_type="ols", x=["x"], y="y")["run_id"]
    for column, token, ids in [("parcel", str(WIDE), range(30, 60)), ("parcel", str(WIDE) + ".0", range(30, 60)),
                               ("parcel", "9.007199254740993e15", range(30, 60)), ("code", "007", range(0, 60, 3))]:
        options = {"filters": [{"column": column, "op": "eq", "value": token}]}
        args = root, run, "stage:cleaned", {"format": "csv", **options}
        preview = preview_export(*args)
        assert preview["rows"] == len(ids)
        assert [row["idx"] for row in preview["sample"]] == list(ids)[:len(preview["sample"])]
        saved = export_dataset(*args)
        path = root / "runs" / run / "exports/data" / saved["artifact_id"].split("_")[-1] / saved["filename"]
        data = pd.read_csv(path, dtype={"code": str})
        assert data.idx.tolist() == list(ids)
        assert data[column].tolist() == frame.loc[list(ids), column].tolist()
    spec = DataTransformSpecV1(run, "stage:cleaned", "cleaned_dataset", "subset",
                               {"filters": [{"column": "parcel", "op": "between", "value": [str(WIDE), f"{WIDE}0e-1"]}]})
    view = preview_data_transform(root, spec)
    assert view.row_count_after == 30
    child = apply_data_transform(root, spec, view)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/data-operations/model-run", params={"project_root": str(root)}, json={
            "source_run_id": run, "source_node_id": child.child_node_id, "source_artifact_id": child.artifact_id,
            "model_type": "ols", "y": "y", "x": ["x"], "covariance": "robust"})
        created = response.json()["run_id"]
        finished(client, root, created)
    folder = root / "runs" / created
    assert pd.read_parquet(folder / "processed/cleaned_dataset.parquet").idx.tolist() == list(range(30, 60))
    coef = json.loads((folder / "model_results/ols_1.json").read_bytes())["coefficients"]["x"]
    assert coef["estimate"] == pytest.approx(3, abs=1e-13)
    assert coef["std_error"] == pytest.approx(0.018253878743972156, abs=1e-15)


@pytest.mark.parametrize("value", [128, -129])
def test_a_typed_integer_must_fit_the_target_storage(value):
    frame = pd.DataFrame({"code": pd.array([0, None], dtype="Int8")})
    with pytest.raises(ValueError, match="code.*-128 to 127"):
        get_data_operation("fill_missing").run(frame, {
            "strategies": [{"column": "code", "strategy": "constant", "value": value}]})
