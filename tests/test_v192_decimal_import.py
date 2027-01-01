import io
import json

import pandas as pd
import pytest

from consistency_cases import analysis, wide_data
from workbench import column_types
from workbench.cleaning import read_column
from workbench.code_execution import CodeExecuteSpecV1, _run_code
from workbench.tabular_io import read_upload


def spell(value, form):
    if form == "scientific":
        return f"{value * 10}e-1"
    if form == "exponent":
        return f"{value}E+0"
    return f"{value}.0"


@pytest.mark.parametrize("origin", [2**53, -(2**55), 2**63 + 15, 2**64 - 3, -(2**63)])
@pytest.mark.parametrize("form", ["scientific", "exponent", "dot", "mixed"])
def test_even_one_decimal_token_cannot_change_a_whole_column(origin, form):
    values = [origin + j for j in range(3)]
    text = [spell(v, form) if form != "mixed" or v == values[-1] else str(v) for v in values]
    raw = "id,x\n0,\n" + "".join(f"{j}, {token} \n" for j, token in enumerate(text, 1))
    table = read_upload(io.BytesIO(raw.encode()), suffix=".csv")
    assert pd.isna(table.x.iloc[0])
    assert [int(v) for v in table.x.iloc[1:]] == values
    assert table.x.dtype.kind in "iu"


@pytest.mark.parametrize("missing", [False, True])
def test_csv_to_model_preserves_the_same_contrasts_with_and_without_blanks(tmp_path, missing):
    data = wide_data()
    text = data.to_csv(index=False).replace("9007199254740993", "9.007199254740993e15")
    if missing:
        text += "90,,9\n"
    run, model = analysis(tmp_path, text, covariance="unadjusted")
    clean = pd.read_parquet(run / "processed/cleaned_dataset.parquet")
    assert clean.x.iloc[:90].tolist() == data.x.tolist()
    slope = model["coefficients"]["x"]
    assert model["nobs"] == 90
    assert slope["estimate"] == pytest.approx(1.5, abs=1e-12)
    assert slope["p_value"] == pytest.approx(.00611203119861227, abs=1e-12)
    assert json.loads((run / "run_inputs.json").read_bytes())["form"]["column_types_version"] == 4


def test_code_step_uses_the_same_original_tokens_as_the_analysis(tmp_path):
    folder = tmp_path / "raw_snapshot"
    folder.mkdir()
    path = folder / "input.csv"
    path.write_text("x,n\n9007199254740992,0\n9.007199254740993e15,1\n,2\n")
    spec = CodeExecuteSpecV1(source_run_id="r", source_node_id="stage:raw",
                             source_artifact_id="raw_input.csv", code="result = df")
    result = _run_code(path, spec)
    assert result.ok, result.error
    assert int(result.frame.x.iloc[1]) == 2**53 + 1 and pd.isna(result.frame.x.iloc[2])


def test_legacy_reading_and_literal_identifiers_are_preserved():
    def read(token):
        return read_upload(io.BytesIO(f"x\n9007199254740993.0\n{token}\n".encode()), suffix=".csv").x
    with column_types.applying(3):
        assert read(2**53).nunique() == 1
    assert read("007").tolist() == ["9007199254740993.0", "007"]
    assert read("007").dtype.kind not in "iuf"


@pytest.mark.parametrize("second", ["1.5", "9007199254740993.25", "1e10000000", "1e-10000000", str(2**64 + 1)])
def test_unsafe_mixtures_stay_literal_or_refuse_a_lossy_numeric_conversion(second):
    raw = ["9007199254740993.0", second]
    try:
        table = read_upload(io.BytesIO(("amount\n" + "\n".join(raw) + "\n").encode()), suffix=".csv")
        assert table.amount.tolist() == raw
        assert read_column(table.amount).kind == "text"
    except ValueError as error:
        assert "amount" in str(error) and "text" in str(error).lower()


@pytest.mark.parametrize("unit", [2**53, 2**63, 2**64 - 3, -(2**63)])
def test_verified_projection_matches_csv_row_identities_in_both_directions(tmp_path, unit):
    from test_v192_data_registered import projected

    path = tmp_path / "source.csv"
    values = [unit + 1, unit, unit + 2]
    for sequence in (values, values[::-1]):
        path.write_text("x,unused\n" + "".join(f"{v}0e-1,1\n" for v in sequence))
        saved = projected(path, ["x"])
        assert saved.columns["x"].values.tolist() == sequence


def test_projected_input_and_preview_never_round_even_the_first_row(tmp_path):
    from workbench.upload_preview import preview_table

    path = tmp_path / "source.csv"
    path.write_text("x,z\n9.007199254740993e15,0\n9007199254740992,1\n")
    assert int(read_upload(path, nrows=1).x.iloc[0]) == 2**53 + 1
    shown = preview_table(path, row_limit=1, max_rows=100, max_sheets=5, sheet_name=None, transpose=False)
    assert str(shown["rows"][0]["x"]) == "9007199254740993"

@pytest.mark.parametrize("spelling", ["", ".0", "e0"])
@pytest.mark.parametrize("blank", [False,True])
def test_widely_spaced_integer_contrasts_still_have_to_be_exact(spelling, blank):
    from workbench.cleaning import numbers_to_fit
    from workbench.econometrics.fit_support import ContrastError, linear_sample

    raw = (f"x,y\n0{spelling},0\n1{spelling},1\n{2**60}{spelling},2\n" + (",3\n" if blank else ""))
    data = read_upload(io.BytesIO(raw.encode()), suffix=".csv")
    assert [int(x) for x in data.x.dropna()] == [0, 1, 2**60]
    with pytest.raises(ContrastError, match="x.*origin"):
        linear_sample(numbers_to_fit(data, ["x"]), ["x"])


@pytest.mark.parametrize("scale", [10**16, -10**16, 2**58])
def test_binary_scaling_requires_exact_units_and_does_not_change_v6(scale):
    from workbench.econometrics.fit_support import ContrastError, linear_sample
    from workbench.contracts.model.result_versions import applying_fit_policy

    frame = pd.DataFrame({"x": pd.array([scale, 3*scale, 5*scale, None], dtype="Int64")})
    with applying_fit_policy({"fit_policy_version": 6}), pytest.raises(ContrastError, match="x.*origin"):
        linear_sample(frame, ["x"])
    fitted, origins = linear_sample(frame, ["x"])
    assert [int(v) + origins.get("x", 0) for v in fitted.x.dropna()] == frame.x.dropna().tolist()
    frame.iloc[2, 0] += 1
    with pytest.raises(ContrastError, match="x.*origin"):
        linear_sample(frame, ["x"])
