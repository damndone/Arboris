import json

import numpy as np
import pandas as pd
import pytest

from test_arma_garch_blank_values import OPTIONS, client, create_project, submit_run
from workbench.contracts.model.arma_garch import ArmaGarchAnalysisContract
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.engine.packs.arma_garch.errors import ArmaGarchInputError
from workbench.engine.packs.arma_garch.input import audit_time_value_input, prepare_arma_garch_input
from workbench.engine.packs.arma_garch.transforms import LINEAGE_COLUMN, TRANSFORMED_VALUE_COLUMN

DROP = "drop_missing_confirmed"
OPTIONS_FOR_SERIES = {**OPTIONS, "time_column": "day", "value_column": "level", "missing_value_policy": DROP}
CONTRACT = ArmaGarchAnalysisContract.from_dict(OPTIONS_FOR_SERIES)


def levels():
    innovations = np.random.default_rng(162).normal(0, .013, 500)
    innovations[250:252] = [.12, -.13]
    return pd.DataFrame({"day": pd.bdate_range("2018-01-01", periods=500),
                         "level": (100*np.exp(np.cumsum(innovations))).astype(object)})


def preflight(root, csv, policy=DROP):
    return client.post("/runs/arma-garch/transform-preflight", data={
        "project_root": str(root), "time_column": "day", "value_column": "level",
        "missing_value_policy": policy}, files={"file": (csv.name, csv.read_bytes(), "text/csv")})


def execute(root, csv):
    rid, state = submit_run(root, csv, {"model_type": "time_series.arma_garch", "y": "level",
        "time_col": "day", "model_options": json.dumps(OPTIONS_FOR_SERIES)})
    return root / "runs" / rid, state


@pytest.mark.parametrize("bad", ["invalid", "NaN", "NULL", "NA", "1e1000", "-Infinity", "inf"])
@pytest.mark.parametrize("policy", ["block", DROP])
def test_only_explicit_absences_are_eligible_even_when_there_are_also_real_blanks(tmp_path, bad, policy):
    root = create_project(tmp_path, "audit").root
    frame = levels()
    frame.loc[[17, 250], "level"] = [None, bad]
    csv = tmp_path / "series.csv"
    frame.to_csv(csv, index=False)
    response = preflight(root, csv, policy)
    assert response.status_code == 422
    info = response.json()["detail"]
    assert info["code"] == ("NONFINITE_VALUES" if "inf" in bad.lower() else "VALUE_PARSE_FAILED")
    assert "251" in info["message"] and "level" in info["message"] and "correct" in info["message"].lower()
    assert info["evidence"]["source_rows"] == [251]
    assert info["evidence"]["missing_value_count"] == 1
    assert "drop_missing_confirmed" not in json.dumps(info["recommended_actions"])


@pytest.mark.parametrize("bad", ["invalid", "NA", "-inf"])
def test_the_run_rejects_the_same_cell_without_publishing_a_fit(tmp_path, bad):
    root = create_project(tmp_path, "series").root
    frame = levels()
    frame.loc[250, "level"] = bad
    csv = tmp_path / "series.csv"
    frame.to_csv(csv, index=False)
    run, status = execute(root, csv)
    assert status == "failed"
    error = (run / "errors.json").read_text()
    assert "level" in error and "251" in error
    assert not list(run.rglob("ts.parameters.json"))


def test_original_positions_precede_sorting_filtering_and_reindexing():
    frame = levels().iloc[::-1].copy()
    frame.index = np.arange(len(frame)) // 2
    frame.iloc[[2, 6, 13], 1] = [None, "bad", np.inf]
    audited = audit_time_value_input(frame, CONTRACT)
    assert audited.data_quality.numeric_parse_failure_count == 1
    assert audited.data_quality.nonfinite_value_count == 1
    assert audited.time_index.original_row_count == 500
    with pytest.raises(ArmaGarchInputError) as caught:
        prepare_arma_garch_input(frame, CONTRACT)
    assert list(caught.value.evidence["source_rows"]) == [7, 14]
    assert caught.value.evidence["missing_value_count"] == 1
    assert caught.value.evidence["nonfinite_value_count"] == 1


def test_actual_exclusion_preserves_its_count_and_the_gap_in_the_transformation(tmp_path):
    frame = levels()
    original = prepare_arma_garch_input(frame, CONTRACT).transformed_view
    np.testing.assert_allclose(original[TRANSFORMED_VALUE_COLUMN].iloc[249:251], [12, -13], rtol=0, atol=1e-12)
    frame.loc[250, "level"] = None
    cleaned = prepare_arma_garch_input(frame, CONTRACT)
    assert len(cleaned.transformed_view) == 498
    bridge = cleaned.transformed_view.iloc[249]
    assert bridge[LINEAGE_COLUMN] == ("source-row:0000000249", "source-row:0000000251")
    assert bridge[TRANSFORMED_VALUE_COLUMN] == pytest.approx(-1, abs=1e-12)
    root = create_project(tmp_path, "blank").root
    csv = tmp_path / "series.csv"
    frame.to_csv(csv, index=False)
    response = preflight(root, csv).json()
    assert (response["source_row_count"], response["analysis_row_count"]) == (500, 499)
    run, status = execute(root, csv)
    assert status == "completed"
    audit = json.loads(next(run.rglob("ts.data_audit.json")).read_bytes())["payload"]
    assert audit["time_index"]["original_row_count"] == 500
    assert audit["data_quality"]["numeric_parse_failure_count"] == 0
    info, = [d["evidence"] for d in audit["diagnostics"] if d["code"] == "MISSING_OBSERVATIONS_EXCLUDED"]
    assert info["source_row_count"] == 500 and info["excluded_missing_count"] == 1
    assert info["excluded_blank_count"] == 1 and info["excluded_declared_count"] == 0
    assert info["analysis_row_count"] == 499 and info["bridged_gaps"] == 1
    assert info == next(d["evidence"] for d in response["diagnostics"] if d["code"] == "MISSING_OBSERVATIONS_EXCLUDED")


def test_legacy_transform_and_empty_boundaries():
    frame = levels()
    frame.loc[250, "level"] = "bad"
    with applying_fit_policy({"fit_policy_version": 5}):
        prepared = prepare_arma_garch_input(frame, CONTRACT)
        assert len(prepared.transformed_view) == 498
        assert prepared.audited.data_quality.numeric_parse_failure_count == 0
    for bad in [frame.iloc[:0], frame.assign(level=None), frame.assign(level=3)]:
        with pytest.raises(ArmaGarchInputError):
            prepare_arma_garch_input(bad, CONTRACT)


@pytest.mark.parametrize("code", ["NA", "declared-absent"])
def test_explicit_missing_codes_must_match_in_preview_and_final_audit(tmp_path, code):
    root = create_project(tmp_path, "declared").root
    frame = levels()
    frame.loc[[125, 250], "level"] = [code, None]
    src = tmp_path / "declared.csv"
    frame.to_csv(src, index=False)
    labels = json.dumps({"user_missing_values": {"level": [code]}})
    result = client.post("/runs/arma-garch/transform-preflight", data={
        "project_root": str(root), "time_column": "day", "value_column": "level", "labels": labels,
        "missing_value_policy": DROP}, files={"file": (src.name, src.read_bytes(), "text/csv")})
    assert result.status_code == 200
    note = next(d["evidence"] for d in result.json()["diagnostics"] if d["code"] == "MISSING_OBSERVATIONS_EXCLUDED")
    assert note["excluded_blank_count"] == note["excluded_declared_count"] == 1
    assert note["bridged_gaps"] == 2
    run, status = submit_run(root, src, {"model_type": "time_series.arma_garch", "y": "level",
        "time_col": "day", "model_options": json.dumps(OPTIONS_FOR_SERIES), "labels": labels})
    assert status == "completed"
    folder = root / "runs" / run
    audit = json.loads(next(folder.rglob("ts.data_audit.json")).read_bytes())["payload"]
    assert note == next(d["evidence"] for d in audit["diagnostics"] if d["code"] == "MISSING_OBSERVATIONS_EXCLUDED")
    assert json.loads((folder/"measurement/user_missing.json").read_bytes())["columns"]["level"]["converted"] == 1
    assert json.loads(next(folder.rglob("ts.analysis_view_manifest.json")).read_bytes())["payload"]["row_count"] == 497
    from workbench.agent.context_compiler import read_completion_artifact, read_garch_completion_product

    product = read_garch_completion_product(folder, read_completion_artifact(folder, "arma_garch_1"))
    assert product is not None and product[0]["nobs"] == 497


@pytest.mark.parametrize("item", ["1e-600", "1e500", "1_00", " - ", "true"])
def test_non_numeric_and_unrepresentable_lexemes_are_not_prices(tmp_path, item):
    data = levels()
    data.loc[250, "level"] = item
    csv = tmp_path / "values.csv"
    data.to_csv(csv, index=False)
    root = create_project(tmp_path, "series").root
    response = preflight(root, csv)
    assert response.status_code == 422 and response.json()["detail"]["evidence"]["source_rows"] == [251]


@pytest.mark.parametrize("text", ["9007199254740993", "-9007199254740993.0", "9.007199254740993e15"])
def test_unrepresentable_whole_levels_cannot_merge_with_their_neighbor(tmp_path, text):
    frame = levels()
    frame.loc[250, "level"] = text
    src = tmp_path / "wide.csv"
    frame.to_csv(src, index=False)
    response = preflight(create_project(tmp_path, "wide").root, src)
    assert response.status_code == 422 and "251" in response.json()["detail"]["message"]


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_numeric_codes_are_not_changed_to_text_by_the_audit(tmp_path, kind):
    data = levels()
    data.loc[150, "level"] = 999.0
    src = tmp_path / ("coded." + kind)
    (data.to_excel if kind == "xlsx" else data.to_csv)(src, index=False)
    root = create_project(tmp_path, "series").root
    r = client.post("/runs/arma-garch/transform-preflight", data={
        "project_root": str(root), "time_column": "day", "value_column": "level",
        "labels": json.dumps({"user_missing_values": {"level": [999]}}),
        "missing_value_policy": DROP}, files={"file": (src.name, src.read_bytes())})
    assert r.status_code == 200 and r.json()["analysis_row_count"] == 499


def test_discarding_blank_prices_does_not_hide_invalid_timestamps_or_nonpositive_log_inputs():
    data = levels().astype({"day": "object"})
    data.loc[250, ["day", "level"]] = ["broken", None]
    with pytest.raises(ArmaGarchInputError) as malformed:
        prepare_arma_garch_input(data, CONTRACT)
    assert "day" in str(malformed.value) and malformed.value.evidence["source_rows"] == (251,)
    data.loc[250, ["day", "level"]] = [pd.Timestamp("2030-01-01"), 0]
    with pytest.raises(ArmaGarchInputError) as zero:
        prepare_arma_garch_input(data, CONTRACT)
    assert "level" in str(zero.value) and zero.value.evidence["source_rows"] == (251,)


@pytest.mark.parametrize("item", ["1e-600", "NULL", "1e 2", True])
def test_workbook_literals_are_still_distinct_from_blanks(tmp_path, item):
    data = levels()
    data.loc[127, "level"] = item
    src = tmp_path / "values.xlsx"
    data.to_excel(src, index=False)
    response = preflight(create_project(tmp_path, "series").root, src)
    assert response.status_code == 422 and response.json()["detail"]["evidence"]["source_rows"] == [128]


def test_native_workbook_error_is_not_an_empty_cell(tmp_path):
    frame = levels()
    frame.loc[14, "level"] = "#DIV/0!"
    src = tmp_path / "division.xlsx"
    frame.to_excel(src, index=False, engine="openpyxl")
    r = preflight(create_project(tmp_path, "book").root, src)
    assert r.status_code == 422 and r.json()["detail"]["evidence"]["source_rows"] == [15]


def test_transposed_numeric_dates_never_force_conversion_before_the_audit(tmp_path):
    frame = levels()
    frame["day"] = np.arange(len(frame))
    frame.loc[250, "level"] = "1e-600"
    src = tmp_path / "wide.csv"
    frame.T.to_csv(src)
    root = create_project(tmp_path, "rotated").root
    r = client.post("/runs/arma-garch/transform-preflight", data={
        "project_root": str(root), "time_column": "day", "value_column": "level",
        "time_index_semantics": "observation_order", "transpose": "true",
        "missing_value_policy": DROP}, files={"file": (src.name, src.read_bytes())})
    assert r.status_code == 422 and r.json()["detail"]["evidence"]["source_rows"] == [251]
