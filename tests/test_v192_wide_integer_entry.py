"""Long integers survive the way in and out: a CSV with blanks, the data view, a typed filter, models and generated code."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from test_script_export_data_oracles import execute, fresh_directory
from workbench.api import app
from workbench.cleaning import numbers_to_fit, read_column
from workbench.code_execution import CodeExecuteSpecV1, _run_code
from workbench.column_types import CURRENT, EXACT_INTEGERS, LOSSY, applying
from workbench.data_operations import DataTransformSpecV1, apply_data_transform, preview_data_transform
from workbench.data_operations.common import with_exact_targets
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.script_export.builder import build_script_plan
from workbench.script_export.plan import ScriptExportRefusal
from workbench.script_export.render import export_script
from workbench.tabular_io import read_upload

WIDE = 2**53 + 1
COUNT = 60


def _upload(tmp_path, text: str, **options) -> pd.DataFrame:
    path = tmp_path / "u.csv"
    path.write_text(text)
    with applying(options.pop("version", CURRENT)):
        return read_upload(path, **options)


@pytest.mark.parametrize("cells, kind, expected", [
    ([WIDE, "", 4], "Int64", [WIDE, None, 4]), ([2**63 - 1, "", 4], "Int64", [2**63 - 1, None, 4]),
    ([-WIDE, "NA", 4], "Int64", [-WIDE, None, 4]),
])
def test_a_csv_column_of_long_integers_with_blanks_keeps_every_digit(tmp_path, cells, kind, expected) -> None:
    frame = _upload(tmp_path, "id,x\n" + "".join(f"{cell},1\n" for cell in cells))
    assert frame["id"].dtype == kind
    assert [None if pd.isna(value) else int(value) for value in frame["id"]] == expected


@pytest.mark.parametrize("cells,literal", [
    ([1, "", 3], False), ([2**53, "", 2], False), (["1e300", "", 5], True),
    ([WIDE, "", "0.5"], True), (["1.5e16", "", 1], False),
])
def test_other_csv_numbers_with_blanks_stay_decimals(tmp_path, cells, literal) -> None:
    text = "id,x\n" + "".join(f"{cell},1\n" for cell in cells)
    previous = _upload(tmp_path, text, version=EXACT_INTEGERS)["id"]
    assert previous.dtype == "float64"
    assert np.isnan(previous.iloc[1]) and previous.dropna().tolist() == [float(cells[0]), float(cells[2])]
    current = _upload(tmp_path, text)["id"]
    if literal:
        assert current.dtype == "str" and read_column(current).kind == "text"
        assert pd.isna(current.iloc[1]) and current.dropna().tolist() == [str(cells[0]), str(cells[2])]
    else:
        pd.testing.assert_series_equal(current, previous, check_exact=True)


@pytest.mark.parametrize("cells, kind, expected", [
    ([2**64 - 1, "", 4], "UInt64", [2**64 - 1, None, 4]), ([2**63, "NA", 4], "UInt64", [2**63, None, 4]),
    ([2**63, -1, ""], "str", [str(2**63), "-1", None]), ([10**20, 1.5, ""], "float64", [1e20, 1.5, None]),
])
def test_a_number_beyond_signed_integers_leaves_a_blank_missing(tmp_path, cells, kind, expected) -> None:
    frame = _upload(tmp_path, "id,x\n" + "".join(f"{cell},1\n" for cell in cells))
    assert frame["id"].dtype == kind and [None if pd.isna(value) else value for value in frame["id"]] == expected


def test_a_saved_analysis_reads_its_file_under_the_rules_it_recorded(tmp_path) -> None:
    assert _upload(tmp_path, f"id,x\n{WIDE},1\n,2\n", version=LOSSY)["id"].dtype == "float64"


def test_a_repeated_header_and_a_limited_read_keep_long_integers(tmp_path) -> None:
    text = f"id,id,x\n{WIDE},{WIDE + 2},1\n,,2\n3,4,5\n"
    frame = _upload(tmp_path, text)
    assert frame["id"].tolist()[0] == WIDE and frame["id.1"].tolist()[0] == WIDE + 2
    text += "0.5,,1\n"
    assert len(_upload(tmp_path, text, nrows=2)) == 2 and _upload(tmp_path, text, nrows=2)["id"].dtype == "Int64"


def _table(unit=WIDE) -> pd.DataFrame:
    noise = np.random.default_rng(3).normal(size=(COUNT, 2))
    return pd.DataFrame({
        "y": 1 + noise[:, 0] + noise[:, 1], "x": noise[:, 0],
        "id": pd.array([WIDE + 2 * (i // 3) if i % 7 else None for i in range(COUNT)], dtype="Int64"),
        "size": pd.array([unit * (i % 11 + 1) if i % 5 else None for i in range(COUNT)], dtype="Int64"),
        "site": [WIDE + 2 * (i // 5) for i in range(COUNT)],
    })


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    folder = tmp_path_factory.mktemp("wide")
    source = folder / "u.csv"
    _table().to_csv(source, index=False)
    return create_project(folder, "p").root, source


def _fit(project, **options):
    root, source = project
    run = run_workflow(root, [source], mode="auto", **{"model_type": "ols", "y": "y", "x": ["x"], **options})["run_id"]
    return root / "runs" / run


def _previous_fit(project, monkeypatch, **options):
    with monkeypatch.context() as patch:
        patch.setattr("workbench.column_types.CURRENT", EXACT_INTEGERS)
        patch.setattr("workbench.contracts.model.result_versions.CURRENT_FIT_POLICY", 6)
        run = _fit(project, **options)
    form = json.loads((run/"run_inputs.json").read_bytes())["form"]
    assert form["column_types_version"] == EXACT_INTEGERS and form["fit_policy_version"] == 6
    return run


def _exact_units(folder):
    source = folder / "exact.csv"
    _table(2**53).to_csv(source, index=False)
    return create_project(folder, "exact").root, source


def _estimates(folder):
    kernel = json.loads((folder / "model_results" / "inference_kernels" / "ols_1.json").read_text())
    return dict(zip(kernel["param_names"], kernel["params"]))


@pytest.mark.parametrize("y, x", [("y", ["x", "size"]), ("size", ["x"])])
@pytest.mark.parametrize("previous", [True, False])
def test_a_model_measures_a_long_integer_column_with_blanks(project, y, x, previous, tmp_path, monkeypatch) -> None:
    import statsmodels.api as sm
    from test_v192_engine_versions import _rerun

    if previous:
        run = _previous_fit(project, monkeypatch, y=y, x=x)
        data = _table()
    else:
        run = _fit(_exact_units(tmp_path), y=y, x=x)
        data = _table(2**53)
    estimates = _estimates(run)
    replay = _rerun(run, {})
    for name in ("model_results/ols_1.json", "model_results/inference_kernels/ols_1.json"):
        assert (run/name).read_bytes() == (replay/name).read_bytes()
    frame = data.astype({"size": "Float64"}).astype({"size": "float64"}).dropna(subset=["size"])
    scale = {"size": 1e16}
    design = pd.DataFrame({name: frame[name] / scale.get(name, 1) for name in x})
    fitted = sm.OLS(frame[y] / scale.get(y, 1), sm.add_constant(design)).fit().params
    for name in x:
        assert estimates[name] == pytest.approx(fitted[name] * scale.get(y, 1) / scale.get(name, 1), rel=1e-7)


@pytest.mark.parametrize("y, x", [("y", ["x", "size"]), ("size", ["x"])])
def test_the_saved_dataset_keeps_the_digits_the_fit_rounds(project, y, x) -> None:
    folder = _fit(project, x=x, y=y)
    assert json.loads((folder/"run_manifest.json").read_bytes())["status"] == "failed"
    issues = json.loads((folder/"errors.json").read_bytes())["issues"]
    assert any("NUMERIC_CONTRAST_UNSAFE: size" in item["message"] and "unit" in item["message"] for item in issues)
    assert not (folder/"model_results/ols_1.json").exists()
    with pytest.raises(ScriptExportRefusal, match="completed owner"):
        build_script_plan(project[0], folder.name, "model:ols_1")
    saved = pd.read_parquet(folder / "processed" / "cleaned_dataset.parquet")
    assert saved["size"].equals(_table()["size"]) and saved["id"].equals(_table()["id"])


def test_identifiers_a_decimal_would_merge_stay_apart_unless_measured() -> None:
    frame = pd.DataFrame({"id": pd.array([WIDE - 1, WIDE, None], dtype="Int64"), "n": pd.array([1, None, 3], dtype="Int64")})
    with applying(CURRENT):
        assert numbers_to_fit(frame, ["id", "n"])["id"].equals(frame["id"])
        assert numbers_to_fit(frame, ["n"])["id"].equals(frame["id"])
        assert numbers_to_fit(frame, ["n"])["n"].dtype == "float64"
        assert numbers_to_fit(frame[["id"]].dropna(), ["id"])["id"].dtype == "Int64"
    with applying(EXACT_INTEGERS):
        kept = numbers_to_fit(frame, ["n"])
        assert kept["id"].equals(frame["id"]) and kept["n"].dtype == "float64"
        assert numbers_to_fit(frame, ["id"])["id"].dtype == "float64"
        assert numbers_to_fit(frame[["id"]].dropna(), ["id"])["id"].dtype == "Int64"
    with applying(LOSSY):
        assert numbers_to_fit(frame, ["id", "n"]) is frame


def test_the_data_view_shows_and_filters_every_digit(project) -> None:
    root, _ = project
    run = _fit(project).name
    page = TestClient(app).get(f"/runs/{run}/datasets/rows",
                               params={"project_root": str(root), "node_id": "stage:raw", "limit": COUNT}).json()["rows"]
    assert page[0]["id"] is None and page[1]["id"] == WIDE and page[4]["id"] == WIDE + 2
    spec = DataTransformSpecV1(source_run_id=run, source_node_id="stage:raw", source_artifact_id="raw_u.csv", operation="subset",
                               parameters={"filters": [{"column": "id", "op": "eq", "value": str(page[4]["id"])}]})
    made = apply_data_transform(root, spec, preview_data_transform(root, spec))
    kept = TestClient(app).get(f"/runs/{run}/datasets/rows", params={
        "project_root": str(root), "node_id": made.child_node_id, "limit": COUNT}).json()["rows"]
    assert [row["id"] for row in kept] == [WIDE + 2] * 3


@pytest.mark.parametrize("language", ["python", "r"])
def test_an_exported_model_script_reads_the_file_it_was_fitted_on(project, language) -> None:
    root, _ = project
    built = build_script_plan(root, _fit(project).name, "model:ols_1")
    export = export_script(built.plan, language, require_native=True)
    directory = fresh_directory()
    for name, raw in built.files.items():
        (directory / name).write_bytes(raw)
    if language == "python":
        source = next(line.split(" = ")[0] for line in export.text.splitlines() if "wb_read(" in line and " = " in line)
        export = type(export)(**{**export.__dict__, "text": f"{export.text}\nassert int({source}['id'].dropna().iloc[0]) == {WIDE}\n"})
    code, output = execute(export, directory, built.plan)
    assert code == 0, output


@pytest.mark.parametrize("previous", [True, False])
def test_an_exported_script_fits_the_decimals_the_analysis_fitted(project, tmp_path, monkeypatch, previous) -> None:
    if previous:
        run = _previous_fit(project, monkeypatch, x=["x", "size"])
    else:
        run = _fit(_exact_units(tmp_path), x=["x", "size"])
    built = build_script_plan(run.parent.parent, run.name, "model:ols_1")
    conversions = [step for step in built.plan.steps if step.operation == "data.estimation_input"]
    if previous:
        [read] = conversions
        assert read.parameters == {"dates_in_days": (), "decimals": ("size",)}
    else:
        assert not conversions
    directory = fresh_directory()
    for name, raw in built.files.items():
        (directory / name).write_bytes(raw)
    code, output = execute(export_script(built.plan, "r", require_native=False), directory, built.plan)
    assert code == 0, output


def test_a_script_compares_the_integers_the_operation_compared() -> None:
    frame = pd.DataFrame({"id": [WIDE], "name": ["a"]})
    filters = [{"column": "id", "op": "in", "value": [str(WIDE), 5.0]}, {"column": "name", "op": "eq", "value": str(WIDE)},
               {"column": "id", "op": "not_missing"}]
    assert with_exact_targets(frame, {"filters": filters})["filters"] == [
        {"column": "id", "op": "in", "value": [WIDE, 5]}, filters[1], filters[2]]
    rules = [{"from": str(WIDE), "to": 1}, {"from": "else", "to": "copy"}]
    assert with_exact_targets(frame, {"column": "id", "output": "o", "rules": rules})["rules"][0]["from"] == WIDE


def test_sandboxed_code_receives_and_returns_every_digit(project) -> None:
    folder = _fit(project)
    spec = CodeExecuteSpecV1(source_run_id=folder.name, source_node_id="stage:raw", source_artifact_id="raw_u.csv",
                             code="df['next'] = df['id'] + 1\nresult = df")
    outcome = _run_code(next((folder / "raw_snapshot").glob("*.csv")), spec)
    assert outcome.ok, outcome.error
    assert outcome.frame["next"].dropna().tolist() == [value + 1 for value in _table()["id"].dropna()]
