import numpy as np
import pandas as pd
import pytest

from workbench import export_writers as exports, native_io

pytestmark = pytest.mark.skipif(native_io.module() is None, reason="Optional native io_writers build absent")


@pytest.mark.parametrize("single", [True, False])
def test_n64_preserve_nullable_csv_bytes_in_native_chunks(tmp_path, monkeypatch, single):
    frame = pd.DataFrame({
        "i": pd.array([-(2**63), None, 2**63 - 1, 0], dtype="Int64"),
        "u": pd.array([2**64 - 1, 0, None, 2**53 + 1], dtype="UInt64"),
        "narrow": pd.array([127, 0, None, -128], dtype="Int8"),
        "flag": pd.array([False, None, True, True], dtype="boolean"),
    })
    if single:
        frame = frame[["i"]]
    expected = frame.to_csv(index=False).encode()
    monkeypatch.setattr(exports, "_PANDAS_CHUNK_CELLS", 2 * len(frame.columns))

    def forbid_boxing(*args, **kwargs):
        pytest.fail("Pass nullable values and masks directly to the native CSV encoder")

    monkeypatch.setattr(pd.DataFrame, "_get_values_for_csv", forbid_boxing)
    path = tmp_path / "nullable.csv"
    assert exports.write_csv(frame, path)
    assert path.read_bytes() == expected


def test_n64_shared_integer_masks_are_checked_and_apply_to_stata_and_csv():
    writer = native_io.module()
    part = pd.array([7, None, -3], dtype="Int32")
    values, mask = exports._masked_buffers(part, np.int32)
    raw = writer.dta_rows([("l", values, mask)], 0, 3, 3)
    assert raw == np.array([7, 2147483621, -3], dtype="<i4").tobytes()
    with pytest.raises(ValueError, match="missing mask"):
        writer.dta_rows([("l", values, mask[:1])], 0, 3, 3)
    with pytest.raises(ValueError, match="missing mask"):
        writer.csv_rows([("i", values.astype(np.int64), mask[:1])], 0, 3, 3, "\n")


@pytest.mark.parametrize(("unit", "factor"), [("ns", 10**9), ("us", 10**6), ("ms", 10**3)])
def test_n65_native_time_fields_match_legacy_quotient_and_remainder(unit, factor):
    extrema = np.iinfo(np.int64)
    epoch = -315619200 * factor
    ticks = np.array([
        extrema.min, extrema.min + 1, epoch - 1, epoch, epoch + 1, -factor - 1,
        -factor, -2, -1, 0, 1, 2, factor - 1, factor + 1, extrema.max,
    ], dtype=np.int64)
    source = pd.Series(ticks.view(f"datetime64[{unit}]"))[::-1]
    ticks = ticks[::-1]
    whole = (ticks // factor + 315619200).astype(np.float64)
    fraction = (ticks % factor).astype(np.float64)
    expected = whole * 1000 + fraction / factor * 1000
    expected[ticks == extrema.min] = np.nan
    writer = native_io.module()
    spec = exports._datetime_rows(source, unit)(0, len(source))
    assert spec[0] == "t", "Write datetime ticks in the Stata row loop"
    assert writer.dta_rows([spec], 0, len(ticks), len(ticks)) == writer.dta_rows(
        [("d", expected)], 0, len(ticks), len(ticks))


def test_n65_refuse_invalid_datetime_resolution():
    with pytest.raises(ValueError, match="datetime resolution"):
        native_io.module().dta_rows([("t", np.array([1], dtype=np.int64), 0, 0)], 0, 1, 1)
