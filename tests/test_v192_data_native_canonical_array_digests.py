"""Canonical arrays, typed column identities and finite role buffers."""

import numpy as np
import pandas as pd
import pytest

from workbench import native_io
from workbench.canonical import CanonicalJSONError, sha256_canonical
from workbench.data_v2 import FiniteSeries, bitmaps, borrow_design_columns, finite_series
from workbench.engine.packs.arma_garch.input import dataframe_canonical_hash
from workbench.engine.packs.ets.input import ETSModelOptions, prepare_ets_input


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


def cases():
    n = 1000000000000000128
    yield pd.DataFrame({"n": [n], "f": [float(n)]})
    yield pd.DataFrame({"f": [float(n)], "n": [n]})
    yield pd.DataFrame({"n": [n, -2**63], "b": [True, False]})
    yield pd.DataFrame({"空": [None, np.nan, np.inf, -np.inf], "k": [pd.NA, "e\u0301", "\\\n\"", None]},
                       index=pd.Index([1, "x", None, 1], dtype=object))
    yield pd.DataFrame(index=range(1, 4))
    yield pd.DataFrame(columns=["a", "a"])
    yield pd.DataFrame({"t": pd.to_datetime([1, None, 2], utc=True), "k": [("a",), ("a", "b"), ()],
                        "f": [-0., 3.2, 1e-10], "b": [True, True, False]})
    yield pd.DataFrame({"x": np.arange(4097, dtype=np.int32), "f": np.full(4097, -0.0)},
                       index=pd.RangeIndex(4097, 0, -1))


def test_n110_frame_digests_match_legacy_even_when_mixed_numeric_keys_compare_equal(monkeypatch):
    expected = [
        "ecde45da08f440d507a12635e8d608c135d71e8245e9cbc11f14706dc0211634",
        "d05104ca199f97ae6e37110049eff77328b179d679cc4f15b91730d750b6e010",
        "b44e7b78106bd432eb70c4829dedbec999809fc40df775ab17eaf0f57a7640f6",
        "d6887939bddcb248347997db2f46f264ceba188e03605eb0f6960366cf1e74e3",
        "1ba11adfb38a8de4ca99ab9647f07eb2856fcb58f6a3c5584c996939937987af",
        "9f3147038d838928ed9e25db83a9b86d940efb35acd1ed4c262d46947ecea119",
        "5549e9d73ca49b3d6792f6ee2855ea789cc9218f02eb307fb8fc432040c5b148",
        "1d2e5b53d6e4bbbc92fa3dec04f8eb21ac54b76dea4d3b90a88cbe1bc7f71b54",
    ]
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(native_io, "module", lambda: None)
        assert [dataframe_canonical_hash(frame) for frame in cases()] == expected
        with pytest.raises(CanonicalJSONError, match="surrogate"):
            dataframe_canonical_hash(pd.DataFrame({"t": ["\ud800"]}, dtype=object))


def test_n108_finite_extent_ignores_edge_gaps_and_preserves_scale_extremes(monkeypatch):
    values = np.array([np.nan, -0., np.inf, -2., np.nan, 1e-100, -np.inf, np.nan])
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        assert finite_series(values) == FiniteSeries(3, 1, 6, 2, 2, 1, 1, 2., 1e-100)
        assert finite_series(values[::2]) == FiniteSeries(0, 4, 4, 4, 2, 0, 0, 0., np.inf)
        assert finite_series(values[:2]) == FiniteSeries(1, 1, 2, 2, 0, 1, 0, 0., np.inf)
        assert finite_series(values[:0]).count == 0


def test_n108_ets_uses_the_legacy_fingerprint_after_trimming_only_edges():
    values = [0., -0., 3.4, 2., 1., 12., 0.01, 1e-9, 6., 5., 8., 10.]
    options = ETSModelOptions.from_dict({"time_column": "date", "value_column": "y", "error": "add",
                                         "trend": "add", "seasonal": None})
    frame = pd.DataFrame({"date": pd.date_range("2020-01-01", periods=14), "y": [np.nan, *values, np.inf]})
    sample = prepare_ets_input(frame.iloc[::-1], options)
    assert sample.sample_fingerprint == sha256_canonical({
        "endog": "y", "time": "date", "first_timestamp": str(frame.date.iloc[1]),
        "last_timestamp": str(frame.date.iloc[-2]), "n_obs": len(values), "values": values,
    })
    assert sample.endog.tobytes() == np.array(values).tobytes()


def test_n109_calendar_gaps_use_raw_intervals_before_display_rounding():
    from workbench.contracts.model.arma_garch import ArmaGarchAnalysisContract
    from workbench.engine.packs.arma_garch.input import audit_time_value_input

    def audit(times, semantics):
        contract = ArmaGarchAnalysisContract.from_dict({
            "dataset_ref": "dataset:test:1", "time_column": "t", "value_column": "y",
            "time_index_semantics": semantics, "transform": "level", "transform_confirmed": True,
            "validation": {},
        })
        return audit_time_value_input(pd.DataFrame({"t": times, "y": np.arange(len(times))}), contract)

    regular = audit(pd.to_datetime([0, 1, 4, 7, 9], unit="s"), "regular_calendar")
    assert regular.time_index.internal_gap_count == 5
    irregular = audit(pd.to_datetime([0, 10000000, 20000001, 30000001], unit="s"), "regular_calendar")
    assert irregular.time_index.internal_gap_count == 0
    assert irregular.time_index.adjacent_delta_distribution == {"1e+07s": 3}
    zeros = audit([0., -0., 0., -0.], "observation_order")
    assert zeros.time_index.adjacent_delta_distribution == {"-0": 2, "0": 1}


def test_n60_borrow_roles_in_requested_order_even_with_duplicate_row_labels():
    frame = pd.DataFrame({"a": [1., 2.], "b": [2., 3.], "c": [3., 4.], "d": [4., 5.]}, index=[4, 4])
    names = ["a", "c", "d", "b"]
    selected = borrow_design_columns(frame, names)
    pd.testing.assert_frame_equal(selected, frame.loc[:, names])
    for name in names:
        assert np.shares_memory(frame[name].to_numpy(), selected[name].to_numpy()), "Borrow each role before packing the design"
    with pytest.raises(KeyError, match="absent"):
        borrow_design_columns(frame, ["a", "absent"])


def test_n60_preserve_nullable_storage_and_nonunique_selection():
    frame = pd.DataFrame({"a": [1., 2.], "b": pd.array([None, 2], dtype="Int64")})
    for names in (["b", "a"], ["b", "b"]):
        pd.testing.assert_frame_equal(borrow_design_columns(frame, names), frame.loc[:, names])


@pytest.mark.parametrize("step", [1, 2, -1])
def test_n61_select_strided_numeric_rows_without_materializing_a_matrix(step, monkeypatch):
    from workbench.data_v2 import bitmaps, complete_case_count, complete_numeric_design

    values = np.arange(60., dtype=float).reshape(-1, 3)
    values[0, 0], values[3, 1], values[4, 2], values[6, 0] = -0., np.nan, np.nan, np.inf
    frame = pd.DataFrame(values[::step], columns=["y", "x", "z"], copy=False)
    frame["constant"] = 1.
    raw = frame.to_numpy()
    positions = np.flatnonzero(~np.isnan(raw).any(axis=1))
    expected = np.insert(raw[positions], 1, 1., axis=1).T
    borrowed = borrow_design_columns(frame, ["y", "x", "z", "constant"])
    assert not borrowed.y.to_numpy().flags.c_contiguous
    if bitmaps.library() is not None:
        def forbid_matrix(*args, **kwargs):
            pytest.fail("Pass aligned byte strides to the native row selector")
        monkeypatch.setattr(pd.DataFrame, "to_numpy", forbid_matrix)
    assert complete_case_count([borrowed.y, borrowed.x, borrowed.z]) == len(positions)
    kept, sample = complete_numeric_design(borrowed)
    assert np.array_equal(kept, positions)
    assert sample.tobytes() == expected.tobytes()


def test_n61_broadcast_and_invalid_strides():
    from workbench.data_v2 import bitmaps, complete_case_count

    repeated = pd.Series(np.broadcast_to(np.nan, 8), copy=False)
    other = pd.Series(np.arange(8.)[::-1], copy=False)
    assert repeated.to_numpy().strides == (0,)
    assert complete_case_count([repeated, other]) == 0
    if (lib := bitmaps.library()) is not None:
        pointers = np.array([other.to_numpy().ctypes.data], dtype=np.uintp)
        for stride in (1, np.iinfo(np.intp).min):
            steps = np.array([stride], dtype=np.intp)
            assert lib.arboris_data_complete_strided(pointers.ctypes.data, steps.ctypes.data, 1, 2, None) == -1
