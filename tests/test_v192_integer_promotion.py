"""Do not compare a rounded decimal with a saturated integer."""
import json

import numpy as np
import pandas as pd
import pytest

from workbench import column_types
from workbench.data_operation_registry import get_data_operation
from workbench.data_v2 import bitmaps, first_inexact_integer, holds_wide_integer
from workbench.tabular_io import StatisticalFileError, prepare_export, write_prepared
from workbench.user_missing import apply_user_missing, code_mask


KINDS = ("int64", "uint64")


def _edge(kind):
    return int(np.iinfo(kind).max)


def _legacy_saturates(kind):
    with np.errstate(invalid="ignore"):
        return int(np.array([_edge(kind)], dtype=kind).astype("float64").astype(kind)[0]) == _edge(kind)


def _side(kind, values):
    return pd.DataFrame(np.array(list(enumerate(values, 1)), dtype=kind), columns=["key", "token"], copy=False)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("storage", ["plain", "reversed", "stride", "mask", "offset", "foreign", "nullable"])
@pytest.mark.parametrize("native", [True, False])
def test_compare_against_exact_integers_with_any_layout(monkeypatch, kind, storage, native):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    high = _edge(kind)
    exact = high + 1 - 4096
    data = [0, high, exact, high, 2**53 + 1, 2**53, high - 1, int(np.iinfo(kind).min)]
    if kind == "int64":
        data.extend([-2**63 + 1, -2**53 - 1])
    values = np.asarray(data, dtype=kind)
    if storage == "reversed":
        values = values[::-1].copy()[::-1]
    if storage == "stride":
        values = np.repeat(values, 2)[::2]
    if storage == "offset":
        values = np.frombuffer(b"_" + values.tobytes(), dtype=kind, offset=1)
    if storage == "foreign":
        values = values.astype(values.dtype.newbyteorder("S"))
    series = pd.Series(values, copy=False)
    if storage == "nullable":
        series = series.astype("UInt64" if kind == "uint64" else "Int64")
        series.iloc[0] = pd.NA
    assert holds_wide_integer(series)
    for start in range(len(values) + 1):
        flags = np.arange(len(data)) < start
        if storage == "mask":
            flags = np.repeat(flags, 3)[::3]
        expected = next((i for i in range(start, len(data)) if int(float(data[i])) != data[i]), None)
        assert first_inexact_integer(series, pd.Series(flags, copy=False)) == expected


@pytest.mark.parametrize("kind", KINDS)
def test_first_retained_value_at_the_block_boundary(monkeypatch, kind):
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    for n in (0, 1, 65535, 65536, 65537):
        values = np.full(n, 2**53, dtype=kind)
        mask = pd.Series(np.zeros(n, dtype=bool))
        s = pd.Series(values, copy=False)
        assert first_inexact_integer(s, mask) is None
        if n:
            values[-1] = _edge(kind)
            assert first_inexact_integer(s, mask) == n - 1
            mask.iloc[-1] = True
            assert first_inexact_integer(s, mask) is None
        with pytest.raises(ValueError, match="one missing flag"):
            first_inexact_integer(s, pd.Series(np.zeros(n + 1, dtype=bool)))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("native", [True, False])
@pytest.mark.parametrize("op", ["merge", "append", "reshape", "lag", "fill_missing"])
def test_registered_promotions_and_explicit_old_executors(monkeypatch, kind, native, op):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    high = _edge(kind)
    frame = _side(kind, [high, 7])
    left = pd.DataFrame({"key": pd.Series([1, 2, 3], dtype=kind)})
    assert not frame.token.to_numpy(copy=False).flags.c_contiguous
    operation = get_data_operation(op)
    if op == "fill_missing":
        assert operation.operation_version == "v3" and set(operation.previous_versions) == {"v1", "v2"}
    else:
        assert operation.operation_version == "v2" and "v1" in operation.previous_versions
    cases = {
        "merge": (left, {"keys": ["key"], "how": "left"}, frame, "token", 0),
        "append": (left, {"schema_policy": "union"}, frame, "token", 3),
        "reshape": (frame.assign(second=[3.0, None]), {"direction": "wide_to_long", "id_columns": ["key"],
                     "value_columns": ["token", "second"]}, None, "value", 0),
        "lag": (frame, {"columns": ["token"], "lags": [1]}, None, "token_lag1", 1),
    }
    with column_types.applying(2):
        if op == "fill_missing":
            inputs = pd.DataFrame({"token": pd.array([high, None, 7], dtype="Int64" if kind == "int64" else "UInt64")})
            for version in ("v2", "v3"):
                with pytest.raises(ValueError, match="token.*round"):
                    operation.run(inputs, {"strategies": [{"column": "token", "strategy": "mean"}]}, version=version)
            with pytest.raises(ValueError, match="token.*round"):
                operation.run(inputs, {"strategies": [{"column": "token", "strategy": "mean"}]})
            return
        a, params, b, column, position = cases[op]
        new = operation.run(a, params, b)[column]
        assert int(new.iloc[position]) == high and pd.api.types.is_integer_dtype(new)
        assert new.isna().sum() == (3 if op == "append" else 1)
        if op in ("merge", "append"):
            old = operation.run(a, params, b, version="v1")[column]
            if _legacy_saturates(kind):
                assert old.dtype == np.dtype("float64")
                assert old.iloc[position].hex() == float(high).hex()
            else:
                assert pd.api.types.is_integer_dtype(old) and int(old.iloc[position]) == high
    with pytest.raises(ValueError, match="version"):
        operation.run(a, params, b, version="unknown")


@pytest.mark.parametrize("kind", KINDS)
def test_old_missing_code_fallback_and_the_new_named_refusal(monkeypatch, kind):
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    frame = _side(kind, [_edge(kind), 0, 7])
    for version in (1, 2):
        with column_types.applying(version):
            if _legacy_saturates(kind):
                old, _ = apply_user_missing(frame, {"token": [0]})
                assert old.token.iloc[0].hex() == float(_edge(kind)).hex()
            else:
                with pytest.raises(ValueError, match="token.*round"):
                    apply_user_missing(frame, {"token": [0]})
    with pytest.raises(ValueError, match="token.*row 1.*text.*nullable integer"):
        apply_user_missing(frame, {"token": [0]})
    converted, recorded = apply_user_missing(frame, {"token": [str(_edge(kind))]})
    assert pd.isna(converted.token.iloc[0]) and recorded["columns"]["token"]["converted"] == 1
    assert frame.token.iloc[0] == _edge(kind)


@pytest.mark.parametrize("kind", ["int64", "Int64", "uint64", "UInt64"])
@pytest.mark.parametrize("style", ["integer", "text", "signed", "decimal", "scientific", "range"])
def test_match_only_the_intended_missing_code(kind, style):
    n = 2**53 + 1
    s = pd.Series([n - 1, n, n + 1, 0], dtype=kind)
    codes = {"integer": n, "text": str(n), "signed": f" +0{n} ", "decimal": f"{n}.0",
             "scientific": f"{n}0e-1", "range": {"low": n, "high": n}}
    assert code_mask(s, [codes[style]]).tolist() == [False, True, False, False]
    assert not code_mask(s, [f"{n}.1"]).any()
    for version in (1, 2):
        with column_types.applying(version):
            assert code_mask(s, [str(n)]).tolist() == [True, True, False, False]


@pytest.mark.parametrize("kind", KINDS)
def test_code_outside_column_range_cannot_match_the_last_representable_value(kind):
    high = _edge(kind)
    s = pd.Series([high, high - 1, 0], dtype=kind)
    assert code_mask(s, [str(high)]).tolist() == [True, False, False]
    assert not code_mask(s, [str(high + 1), "1e10000000"]).any()
    assert not code_mask(s, [{"low": high + 1, "high": high + 2}]).any()
    assert code_mask(s, [str(high), "0"]).tolist() == [True, False, True]
    assert code_mask(pd.Series(["007", "7"]), ["007"]).tolist() == [True, False]


def test_new_column_rule_and_old_receipts_are_distinct():
    form = {}
    column_types.record_version(form, new_analysis=True)
    assert column_types.recorded_version({"form": form}) == 4
    assert column_types.recorded_version({"form": {}}) == 1
    for v in (1, 2, 3, 4):
        form = {column_types.RECORD_KEY: str(v)}
        column_types.record_version(form, new_analysis=False)
        assert column_types.recorded_version({"form": form}) == v
    for invalid in (True, 0, 5, 2.0, "2"):
        with pytest.raises(ValueError, match="unknown column type"):
            column_types.recorded_version({"form": {column_types.RECORD_KEY: invalid}})


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("fmt", ["csv", "parquet", "xlsx", "dta", "sav", "zsav"])
@pytest.mark.parametrize("mask", [False, True])
def test_dataset_export_keeps_every_digit_or_refuses_before_writing(tmp_path, kind, fmt, mask):
    high = _edge(kind)
    data = _side(kind, [high, 0, 7])
    labels = {"user_missing_values": {"token": [0]}} if mask else {}
    path = tmp_path / f"digits.{fmt}"
    if fmt in ("sav", "zsav", "dta"):
        with pytest.raises(StatisticalFileError, match="token.*CSV.*Parquet"):
            prepare_export(data, labels, fmt)
        assert not path.exists()
        return
    out = prepare_export(data, labels, fmt)
    report = write_prepared(out, path)
    if fmt == "xlsx":
        from openpyxl import load_workbook

        cell = load_workbook(path).active["B2"]
        assert cell.data_type == "s" and cell.value == str(high)
        assert any(n["column"] == "token" and "text" in n["message"] for n in report.notes)
        return
    saved = pd.read_csv(path, dtype=str) if fmt == "csv" else pd.read_parquet(path)
    assert str(saved.token.iloc[0]) == str(high)
    assert pd.isna(saved.token.iloc[1]) == mask
    assert int(data.token.iloc[1]) == 0


def test_a_missing_integer_itself_needs_no_lossy_conversion():
    data = pd.DataFrame({"code": [2**63 - 1, 3, 5]})
    out = prepare_export(data, {"user_missing_values": {"code": [str(2**63 - 1)]}}, "dta")
    assert pd.isna(out.data.code.iloc[0]) and out.data.code.iloc[1:].tolist() == [3, 5]


def _fit_inputs():
    x = [2**53, 2**53 + 1] + [(i - 18) * 2**48 for i in range(36)]
    y = [70, 23] + [2 * i + ((i**2 + 3 * i) % 11) for i in range(36)]
    return pd.DataFrame({"id": range(len(x)), "x": x, "y": y})


def test_only_one_row_is_excluded_and_old_runs_keep_their_original_sample(tmp_path):
    from test_v192_column_types import _model, _rerun, _run
    from workbench.services.dataset_view import dataset_variables

    data = _fit_inputs()
    options = dict(model_type="ols", y="y", x=["x"], covariance="robust", estimation_engine="v1")
    _, saved = _run(tmp_path, data, "csv", **options, labels={"user_missing_values": {"x": [str(2**53 + 1)]}})
    root = saved.parent.parent
    previous, old_form = _rerun(root, saved.name, {column_types.RECORD_KEY: "2"})
    repeated, _ = _rerun(root, previous.name, {})
    current, form = _rerun(root, previous.name, {column_types.RECORD_KEY: "3"})
    assert old_form[column_types.RECORD_KEY] == 2 and form[column_types.RECORD_KEY] == 3
    for run, count in ((saved, 1), (previous, 2), (repeated, 2), (current, 1)):
        assert _model(run)["nobs"] == len(data) - count
        audit = json.loads((run / "measurement/user_missing.json").read_bytes())
        assert audit["columns"]["x"]["converted"] == count
        variables = dataset_variables(root, run.name, "stage:raw")["variables"]
        assert next(v for v in variables if v["name"] == "x")["declared_missing_matches"] == count
    for a, b in ((previous, repeated), (saved, current)):
        for filename in ("model_results/ols_1.json", "model_results/inference_kernels/ols_1.json",
                         "measurement/user_missing.json"):
            assert (a / filename).read_bytes() == (b / filename).read_bytes()
    assert "Column type rule: version 3" in (current / "reports/report.html").read_text()


@pytest.mark.parametrize("kind", KINDS)
def test_exporting_text_labels_leaves_other_integers_and_blanks_unchanged(kind):
    high = _edge(kind)
    data = _side(kind, [high, 0, 7])
    labels = {"user_missing_values": {"token": [0]}, "value_labels": {"token": {"7": "named"}}}
    frame = prepare_export(data, labels, "csv").data
    assert frame.token.iloc[0] == str(high)
    assert pd.isna(frame.token.iloc[1])
    assert frame.token.iloc[2] == "named"


def test_reject_unrepresentable_numeric_missing_codes_in_a_packed_statistical_file():
    data = pd.DataFrame({"x": [2**53, 7, 0]})
    for fmt in ("sav", "zsav"):
        for codes in ([2**53 + 1], [{"low": 2**53 + 1, "high": 2**53 + 2}]):
            with pytest.raises(StatisticalFileError, match="x.*missing.*CSV"):
                prepare_export(data, {"user_missing_values": {"x": codes}}, fmt)


@pytest.mark.parametrize("fmt", ["sav", "zsav", "dta"])
def test_export_refusals_point_to_a_visible_format_and_a_safe_reading_type(fmt):
    frame = pd.DataFrame({"key": [2**53 + 1, 0]})
    with pytest.raises(StatisticalFileError, match="key.*Excel.*CSV.*text.*Python.*Parquet"):
        prepare_export(frame, {}, fmt)
    if fmt != "dta":
        with pytest.raises(StatisticalFileError, match="key.*CSV.*missing.*Python.*Parquet"):
            prepare_export(frame, {"user_missing_values": {"key": [2**53 + 1]}}, fmt)


def test_discrete_codes_cannot_round_to_an_adjacent_value_in_a_decimal_column():
    series = pd.Series([float(2**53), float(2**53 + 2), 0.0])
    for code in (2**53 + 1, str(2**53 + 1), {"low": 2**53 + 1, "high": 2**53 + 1}):
        assert not code_mask(series, [code]).any()
    assert code_mask(series, [{"low": 2**53 + 1, "high": 2**53 + 2}]).tolist() == [False, True, False]


@pytest.mark.parametrize("fmt", ["dta", "sav", "zsav"])
@pytest.mark.parametrize("kind", ["float64", "int64"])
def test_numeric_labels_never_attach_to_the_neighbor(fmt, kind):
    frame = pd.DataFrame({"token": pd.Series([2**53, 7], dtype=kind)})
    metadata = {"value_labels": {"token": {str(2**53 + 1): "other"}}}
    with pytest.raises(StatisticalFileError, match="token.*label.*text"):
        prepare_export(frame, metadata, fmt)
    assert prepare_export(frame, metadata, fmt, value_label_mode="strings").data.token.iloc[0] == str(2**53)


@pytest.mark.parametrize("fmt", ["xlsx", "csv", "parquet"])
def test_even_exact_doubles_stay_whole_when_blanks_are_added(tmp_path, fmt):
    n = 2**53 + 2
    frame = pd.DataFrame({"id": [n, 0]})
    output = prepare_export(frame, {"user_missing_values": {"id": [0]}}, fmt)
    dest = tmp_path / f"retained.{fmt}"
    write_prepared(output, dest)
    if fmt == "xlsx":
        from openpyxl import load_workbook
        assert load_workbook(dest).active["A2"].value == str(n)
    elif fmt == "csv":
        assert pd.read_csv(dest, dtype=str).id.iloc[0] == str(n)
    else:
        assert pd.api.types.is_integer_dtype(pd.read_parquet(dest).id)


@pytest.mark.parametrize("dtype", ["object", "string"])
def test_numeric_ranges_match_long_whole_text_even_with_blanks_and_other_text(dtype):
    n = 2**53 + 1
    values = pd.Series([str(n - 1), str(n), "NA", None, str(n + 1)], dtype=dtype, name="token")
    assert code_mask(values, [{"low": n, "high": n}]).tolist() == [False, True, False, False, False]
    assert code_mask(values, [{"low": 0, "high": n-1}]).tolist() == [True, False, False, False, False]


def test_oversized_numbers_name_the_column_instead_of_overflowing():
    from workbench.user_missing import normalize_user_missing

    for code in (10**400, {"low": 0, "high": 10**400}):
        with pytest.raises(ValueError, match="digits.*finite"):
            normalize_user_missing({"digits": [code]})


def test_adding_a_wide_missing_code_to_an_old_run_requires_the_new_rule(tmp_path):
    from types import SimpleNamespace
    from test_v192_column_types import _rerun, _run
    from workbench.services.run_service import prepare_rerun

    _, saved = _run(tmp_path, _fit_inputs(), "csv", model_type="ols", y="y", x=["x"], covariance="robust",
                    estimation_engine="v1")
    old, _ = _rerun(saved.parent.parent, saved.name, {column_types.RECORD_KEY: "2"})
    inputs = json.loads((old / "run_inputs.json").read_text())
    patch = {"labels": {"user_missing_values": {"x": [str(2**53 + 1)]}}}
    request = SimpleNamespace(source_run_id=old.name, from_node="model:ols_1", op_overrides=patch)
    with pytest.raises(ValueError, match="x.*column type rule 3"):
        prepare_rerun(inputs, request)
    patch[column_types.RECORD_KEY] = "3"
    assert prepare_rerun(inputs, request).form[column_types.RECORD_KEY] == 3
    patch.pop(column_types.RECORD_KEY)
    inputs["form"].update(patch)
    assert prepare_rerun(inputs, request).form[column_types.RECORD_KEY] == 2


@pytest.mark.parametrize("dtype", ["float32", "Float32"])
def test_lower_precision_decimals_do_not_convert_the_bound_down_to_the_column_dtype(dtype):
    n = 2**24 + 1
    series = pd.Series([n-1, n+1, None], dtype=dtype)
    for code in (n, str(n), {"low": n, "high": n}):
        assert not code_mask(series, [code]).any()
    assert code_mask(series, [{"low": n-1, "high": n}]).tolist() == [True, False, False]


@pytest.mark.parametrize("kind", KINDS)
def test_overflow_in_a_string_code_never_expands_into_an_integer(kind):
    s = pd.Series([1, 0, 7], dtype=kind)
    assert not code_mask(s, ["1e9999999", "1e-9999999", "Inf", "NaN", "sNaN"]).any()
    assert not code_mask(s.iloc[:0], ["1"]).any()


def test_text_range_at_the_negative_limit():
    n = -(2**63)
    s = pd.Series([str(n), str(n+1), "other", None], dtype="object")
    assert code_mask(s, [{"low": n+1, "high": n+1}]).tolist() == [False, True, False, False]


def test_nullable_promotion_reads_one_block_at_a_time_when_native_is_absent(monkeypatch):
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    values = pd.Series(pd.array([7] * 65536 + [None, 2**63-1], dtype="Int64"))
    original = pd.Series.to_numpy

    def read(series, *args, **kwargs):
        if pd.api.types.is_integer_dtype(series.dtype):
            assert len(series) <= 65536, "Read a nullable input in blocks before comparing it with decimals"
        return original(series, *args, **kwargs)

    monkeypatch.setattr(pd.Series, "to_numpy", read)
    assert first_inexact_integer(values, values.isna()) == 65537
    assert holds_wide_integer(values)


def test_an_underflowed_code_does_not_turn_zero_into_missing():
    values = pd.Series([0, 1, None], dtype="Float64")
    assert not code_mask(values, ["1e-99999"]).any()


@pytest.mark.parametrize("version,expected", [(None, 2), (1, 2), (2, 2), (3, 1), (4, 1), (5, None)])
def test_variable_counts_use_the_saved_rule_from_one_label_read(tmp_path, monkeypatch, version, expected):
    from unittest.mock import Mock
    from workbench.services import dataset_view

    root = tmp_path / "runs" / "study"
    root.mkdir(parents=True)
    code = 2**53 + 1
    labels = {"variable_labels": {"x": "Parcel"}, "user_missing_values": {"x": [str(code)]}}
    form = {"labels": labels}
    if version is not None:
        form[column_types.RECORD_KEY] = version
    (root / "run_inputs.json").write_text(json.dumps({"form": form}))
    frame = pd.DataFrame({"x": [code - 1, code, 0]})
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *_: ({"source_artifact_id": "raw"}, frame))
    reader = Mock(wraps=dataset_view.read_run_inputs)
    lookup = Mock(wraps=dataset_view.run_labels)
    monkeypatch.setattr(dataset_view, "read_run_inputs", reader)
    monkeypatch.setattr(dataset_view, "run_labels", lookup)
    with column_types.applying(1):
        if expected is None:
            with pytest.raises(ValueError, match="unknown column type rule"):
                dataset_view.dataset_variables(tmp_path, "study", "stage:raw")
        else:
            item, = dataset_view.dataset_variables(tmp_path, "study", "stage:raw")["variables"]
            assert item["variable_label"] == "Parcel" and item["declared_missing_matches"] == expected
            assert sum(row["count"] for row in item["values"]) == 3 - expected
        assert column_types.version_in_force() == 1
    assert lookup.call_count == 1, "Load the saved column rule and labels through the same entry point"
    reader.assert_called_once_with(root.resolve())
    assert dataset_view.run_labels(tmp_path, "study") == labels
