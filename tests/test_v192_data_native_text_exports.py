import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from tests.test_native_io_files import STATA_TIMESTAMP
from workbench import export_writers as exports, native_io

pyreadstat = pytest.importorskip("pyreadstat")
pytestmark = pytest.mark.skipif(native_io.module() is None, reason="Optional native io_writers build absent")


def _text_frame():
    text = pd.concat([
        pd.Series(["prefix", "α", "中文", 'x"y'], dtype="string[pyarrow]").iloc[1:],
        pd.Series([None, "a,b", "line\nbreak", "", "🙂"], dtype="string[pyarrow]"),
    ], ignore_index=True)
    return pd.DataFrame({"label": text, "id": np.arange(len(text))})


def test_n62_stata_export_reuses_arrow_without_python_text_lists(tmp_path, monkeypatch):
    frame = _text_frame()
    reference, actual = tmp_path / "reference.dta", tmp_path / "actual.dta"
    pyreadstat.write_dta(frame, str(reference), version=15)
    monkeypatch.setattr(exports, "_DTA_CHUNK_ROWS", 4)
    monkeypatch.setattr(exports, "_text_rows", lambda *_: pytest.fail("Read UTF-8 row buffers directly"))
    monkeypatch.setattr(exports, "_text_extent", lambda *_: pytest.fail("Measure UTF-8 widths in Arrow"))
    assert exports.write_dta(frame, actual, {"version": 15}, pyreadstat)
    assert STATA_TIMESTAMP.sub(b"", actual.read_bytes()) == STATA_TIMESTAMP.sub(b"", reference.read_bytes())


@pytest.mark.parametrize("kind", [pa.string(), pa.large_string()])
def test_n62_raw_offsets_preserve_width_first_tie_and_embedded_nul(kind, monkeypatch):
    values = pa.chunked_array([
        pa.array(["prefix", "abc", "a\x00b", ""], type=kind).slice(1),
        pa.array([None, "你", "", None], type=kind),
    ])
    monkeypatch.setattr(exports, "_DTA_CHUNK_ROWS", 2)
    assert exports._arrow_extent(values) == (3, 0)
    assert exports._arrow_extent(values.slice(3, 1)) == (-1, -1)
    writer = native_io.module()
    for start, stop in [(0, 2), (1, 6), (5, 7)]:
        spec = (*exports._utf8_buffers(values, start, stop), 3)
        reference = ("s", values.slice(start, stop - start).to_pylist(), 3)
        assert writer.dta_rows([spec], 0, stop - start, stop - start) == writer.dta_rows(
            [reference], 0, stop - start, stop - start)


def test_n62_invalid_native_offsets_fail_before_dereference():
    writer = native_io.module()
    for offsets in ([0], [-1, 1], [1, 0], [0, 2]):
        with pytest.raises(ValueError, match="offset"):
            writer.dta_rows([("a", b"x", np.array(offsets, dtype=np.int64), 1)], 0, 1, 1)
    with pytest.raises(ValueError, match="unknown column"):
        writer.dta_rows([("\x00", b"x")], 0, 1, 1)


def test_n62_validate_utf8_before_bypassing_python_decoding():
    offsets = pa.py_buffer(np.array([0, 1], dtype=np.int64))
    invalid = pa.Array.from_buffers(pa.large_string(), 1, [None, offsets, pa.py_buffer(b"\xff")])
    with pytest.raises(pa.ArrowInvalid, match="UTF8|UTF-8"):
        exports._arrow_strings(pd.Series(pd.arrays.ArrowStringArray(invalid)))


@pytest.mark.parametrize("mixed", [False, True])
def test_n63_match_pandas_csv_without_formatting_arrow_strings(mixed, monkeypatch, tmp_path):
    frame = _text_frame()[["label"]]
    frame.loc[0, "label"] = "carriage\rreturn"
    frame.loc[1, "label"] = "embedded\x00byte"
    if mixed:
        frame["label2"] = _text_frame().label
        frame["numeric"] = [np.nan, np.inf, 2., 3., 4., 5., 6., 7.]
        frame["date"] = pd.date_range("2020-01-01", periods=len(frame))
        frame["other"] = pd.Series(["plain"] * len(frame), dtype="string[python]")
    expected = frame.to_csv(index=False).encode()
    formatter = pd.DataFrame._get_values_for_csv

    def verify(other, **kwargs):
        assert not {"label", "label2"}.intersection(other.columns), "Pass validated Arrow UTF-8 buffers to CSV"
        return formatter(other, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "_get_values_for_csv", verify)
    monkeypatch.setattr(exports, "_PANDAS_CHUNK_CELLS", 4 * len(frame.columns))
    target = tmp_path / "text.csv"
    assert exports.write_csv(frame, target)
    assert target.read_bytes() == expected
