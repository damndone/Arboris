"""Exact decimals must not require a second general-purpose parse of rectangular numeric data."""
from io import BytesIO
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from workbench import column_types, tabular_io
from workbench.data_v2 import bitmaps


def same(table, reference):
    pd.testing.assert_frame_equal(table, reference, check_exact=True)
    for name, column in reference.items():
        if column.dtype.kind == "f":
            assert table[name].to_numpy().tobytes() == column.to_numpy().tobytes()


@pytest.mark.parametrize("ending", (b"\n", b"\r\n"))
@pytest.mark.parametrize("stream", (False, True))
def test_round_trip_without_a_full_generic_parse(tmp_path, ending, stream):
    raw = ending.join([b"id,y,x,flag", b"-3,0.30000000000000004,6,0", b"5,-0.0,-0,1",
                       b"9007199254740991,-1.2000000000000002,1e-21,0"])
    source = BytesIO(raw) if stream else tmp_path / "numbers.csv"
    if not stream:
        source.write_bytes(raw)
    expected = pd.read_csv(BytesIO(raw), float_precision="round_trip", low_memory=False)
    with patch.object(pd, "read_csv", wraps=pd.read_csv) as reader:
        result = tabular_io.read_upload(source, suffix=".csv")
    same(result, expected)
    if bitmaps.library() is not None:
        assert all(c.kwargs.get("nrows") in (0, 1) for c in reader.call_args_list), (
            "Decode plain numeric columns directly with correctly rounded native conversion.")
    else:
        assert reader.called


@pytest.mark.parametrize("first", (-512, -990))
def test_binary64_boundary_and_decimal_rounding(first):
    values = np.random.default_rng(712).uniform(-1, 1, 3072)
    values[::3] *= np.exp2(np.arange(first, first+1024))
    raw = ("decimal,index\n" + "".join(f"{x:.17g},{i}\n" for i, x in enumerate(values))).encode()
    reference = pd.read_csv(BytesIO(raw), low_memory=False, float_precision="round_trip")
    same(tabular_io.read_csv(BytesIO(raw))[0], reference)
    assert reference.decimal.to_numpy().tobytes() == values.tobytes()


@pytest.mark.parametrize("raw", [
    b"x,y\n1,2\n0,1.4\n", b"x,y\n1,2\n3,\n", b"x,y\n1,2\n3\n", b"x,y\n1,2,\n3,4,\n",
    b'x,y\n"1","2"\n"-3","4"\n', b'"a\nb",x\n1,2\n', b"\nx,y\n1,2\n", b"x,y\n1,2\n\n3,4\n",
    b"x,x\n1,2\n3,4\n", b"t,y\n00001,1.5\n00002,2\n", b"x,y\n1,2\n1e400,0\n",
    b"x,y\n-9223372036854775808,1\n,3\n", b"x,y\n9007199254740993.0,1\n9007199254740992,2\n",
    b"x,y\n1e-500,3e-324\nNaN,Inf\n", b"x,y\n", b"\xef\xbb\xbfid,x\n1,3\n2,-0.0\n",
])
def test_match_full_reader_and_identifier_semantics(raw):
    actual = tabular_io.read_upload(BytesIO(raw), suffix=".csv")
    with patch.object(bitmaps, "library", return_value=None):
        reference = tabular_io.read_upload(BytesIO(raw), suffix=".csv")
    same(actual, reference)


def test_declarations_and_recorded_readers_take_priority():
    raw = b"id,x\n2,0.30000000000000004\n5,0.9999999999999999\n"
    for version in (1, 2, 3):
        with column_types.applying(version):
            opts = {} if version == 1 else {"float_precision": "round_trip", "low_memory": False}
            same(tabular_io.read_csv(BytesIO(raw))[0], pd.read_csv(BytesIO(raw), **opts))
    for opts in ({"dtype": {"id": "str"}}, {"nrows": 1}, {"usecols": ["x"]}, {"nrows": 0}):
        conversion = {} if opts.get("nrows") == 0 else {"float_precision": "round_trip", "low_memory": False}
        same(tabular_io.read_csv(BytesIO(raw), **opts)[0], pd.read_csv(BytesIO(raw), **opts, **conversion))
    with pytest.raises(ValueError, match="CSV_ROW_WIDER_THAN_HEADER"):
        tabular_io.read_csv(BytesIO(raw + b"7,1,2\n"))
    with pytest.raises(pd.errors.EmptyDataError):
        tabular_io.read_csv(BytesIO(b""))


@pytest.mark.parametrize("stream", ["file", "memory", "path"])
def test_checked_sources_with_category_columns_need_no_extra_decode(tmp_path, stream):
    data = b"value,city,index\n1.0000000000000002,East,1\n1e-21,West,2\n-0,East,3\n"
    path = tmp_path / "data.csv"
    path.write_bytes(data)
    expected = pd.read_csv(BytesIO(data), float_precision="round_trip", low_memory=False)
    with path.open("rb") as handle:
        source = {"file": handle, "memory": BytesIO(data), "path": path}[stream]
        with patch.object(pd, "read_csv", wraps=pd.read_csv) as reader:
            result = tabular_io.read_upload(source, suffix=".csv")
        same(result, expected)
        if bitmaps.library() is not None:
            assert all(call.kwargs.get("nrows") in (0, 1) for call in reader.call_args_list), (
                "Use one exact decode for the mixed numeric and categorical source used by dataset export.")
        assert not handle.closed


@pytest.mark.parametrize("tokens", [
    ["None", "none", "NULL", "NulL"], ["NA", "NaN", "nan"], ["true", "False", "TRUE"],
    ["Inf", "INFINITY", "-inF"], ["first", "10", "third"], ["A", " B", "C D"],
    ["small", "café", "北京"], ["00", "01", "02"], ["1e-120", "1.2e+60", "12e2"],
    ["-0", "+0", "4"], ["2e-324", "3e-324", "-0e5"], ["1234567890123456789", "-2"],
    ["001.2", "+6", "0.0"], ["2", "1e309", "3"], ["True", "False", "North"],
    ["a" + "b" * i for i in range(300)],
])
def test_type_inference_falls_back_without_reinterpreting_ambiguous_fields(tokens):
    raw = ("value,column\n" + "".join(f"{i},{item}\n" for i, item in enumerate(tokens))).encode()
    result = tabular_io.read_upload(BytesIO(raw), suffix=".csv")
    with patch.object(bitmaps, "library", return_value=None):
        reference = tabular_io.read_upload(BytesIO(raw), suffix=".csv")
    same(result, reference)


@pytest.mark.parametrize("blank", [b"", b" ", b"\t", b" \t"])
def test_byte_order_mark_before_empty_line_preserves_header_inference(blank):
    raw = b"\xef\xbb\xbf" + blank + b"\n2\n-0\n3.4\n"
    actual = tabular_io.read_upload(BytesIO(raw), suffix=".csv")
    with patch.object(bitmaps, "library", return_value=None):
        reference = tabular_io.read_upload(BytesIO(raw), suffix=".csv")
    same(actual, reference)
    assert actual.columns.tolist() == ["2"] and actual.shape == (2, 1)
