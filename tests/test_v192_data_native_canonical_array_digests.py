import numpy as np
import pandas as pd
import pytest

from workbench import native_io
from workbench.canonical import CanonicalJSONError, sha256_canonical


def test_n93_legacy_array_digests_match_matrix_vector_and_metadata_bytes(monkeypatch):
    values = np.resize([-0., 0., 5e-324, 1e-6, -1e21, 1.7976931348623157e308, 1/3], (1367, 3))
    fields = {
        "matrix": values[::-1], "partition": np.array([-(2**63), 4, 2**63 - 1], dtype=np.int64),
        "flags": np.array([False, True]), "metadata": ("e\u0301", True, 3.0, {"quotes": '"'}),
        "empty": np.empty((3, 0)), "time": pd.Series([-0., 0., 1e16, 1.25e-7]),
    }
    expected = sha256_canonical({
        key: list(map(str, value)) if key == "time" else value.tolist() if isinstance(value, np.ndarray) else value
        for key, value in fields.items()
    })
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(native_io, "module", lambda: None)
        assert native_io.canonical_array_sha256(fields, text_fields=("time",)) == expected
        assert native_io.canonical_array_sha256(np.empty(0)) == sha256_canonical([])
        errors = np.array([np.nan, np.inf, -np.inf, -0., -1e-27])
        assert native_io.canonical_array_sha256(errors, nonfinite_as_null=True) == sha256_canonical(
            [None, None, None, -0., -1e-27])
        with pytest.raises(CanonicalJSONError, match="NaN or Infinity"):
            native_io.canonical_array_sha256(errors)
        with pytest.raises(CanonicalJSONError, match="duplicate"):
            native_io.canonical_array_sha256({"e\u0301": errors, "é": errors})


def test_n94_time_input_preserves_calendar_numeric_spelling_and_nested_shape():
    from workbench.engine.packs.time_series.completion import input_fingerprint, ordered_positions
    from workbench.engine.packs.time_series.input import prepare_time_series

    for times in (np.arange(4), np.array([-0., 1e-7, 1e16, 1e18]), pd.date_range("2001-01-01", periods=4, tz="UTC")):
        frame = pd.DataFrame({"t": times, "x": [0., 5e-324, -4., 3.], "z": [1., 0., 2., 3.]}).iloc[::-1]
        for columns in (["x"], ["x", "z"]):
            prepared = prepare_time_series(frame, time_column="t", value_columns=columns, time_order="sort_by_time")
            assert ordered_positions(frame, prepared) == [3, 2, 1, 0]
            expected = sha256_canonical({
                "times": [str(t) for t in prepared.frame.t], "variables": columns, "time_column": "t",
                "values": prepared.frame[columns].to_numpy(dtype=float).tolist(),
            })
            assert input_fingerprint(prepared) == expected


def test_n95_garch_fingerprints_keep_source_rows_calendar_formatting_and_specification(monkeypatch):
    from types import SimpleNamespace
    from workbench.engine.packs.arma_garch import completion

    rows = ["source-row:0000000000", "source-row:0000000002", "source-row:0000000001"]
    times = pd.Series(pd.date_range("2001-01-01", periods=3))
    values = np.array([-0., 1.25e-7, -4.])
    frame = pd.DataFrame({completion.ROW_ID_COLUMN: rows, completion.PARSED_TIME_COLUMN: times,
                          completion.TRANSFORMED_VALUE_COLUMN: values})
    metadata = dict(time_column="Date", value_column="Return", time_index_semantics="observations")
    prepared = SimpleNamespace(transformed_view=frame, contract=SimpleNamespace(**metadata))
    spec = dict.fromkeys(completion.POINT_FIELDS, 1)
    expected = sha256_canonical(dict(metadata, rows=rows, times=times.astype(str).tolist(), values=values.tolist()))
    point = sha256_canonical({"input": expected, "specification": spec})
    calls = []
    original = completion.input_fingerprint
    monkeypatch.setattr(completion, "input_fingerprint", lambda p: calls.append(p) or original(p))
    assert completion.input_and_point_fingerprints(prepared, spec) == (expected, point)
    assert len(calls) == 1, "Reuse the same source fingerprint when binding the fitted specification"
    assert native_io.canonical_array_sha256(frame[completion.ROW_ID_COLUMN]) == sha256_canonical(rows)
