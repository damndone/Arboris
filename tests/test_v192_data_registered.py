"""External writers exercise projected data as an estimator would see it."""
import hashlib
import json
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat
import pytest
from workbench.data_v2 import columns_from_registered_frame, read_registered_columns
from unittest.mock import Mock
from types import SimpleNamespace
from workbench.data_v2 import bitmaps, bounded_distinct_count
from workbench import tabular_io
from workbench.services.pinned_run_directory import open_pinned_run_directory
from workbench.user_missing import code_mask


class Registration:
    def __init__(self, digit):
        self.digest = digit * 64

    def lmm_source_record(self, *, artifact_id):
        return {"artifact_id": artifact_id, "sha256": self.digest}


def projected(path, names):
    content = path.read_bytes()
    record = {"artifact_id": "raw", "path": path.name, "sha256": hashlib.sha256(content).hexdigest()}

    class Snapshot:
        def read_lmm_analysis_source(self, *, artifact_id):
            assert artifact_id == "raw"
            return record, content

    return read_registered_columns(Snapshot(), "raw", names)


@pytest.mark.parametrize("suffix", ["csv", "parquet", "sav", "dta"])
def test_registered_projection_and_sample(tmp_path, suffix):
    frame = pd.DataFrame({"unused": [0, 0, 0, 0], "x": [2., -99., np.nan, 1.],
                          "group": ["b", "a", "a", "b"]})
    from workbench.services.pinned_run_directory import open_pinned_run_directory

    run = tmp_path / "run_1"
    run.mkdir()
    path = run / f"data.{suffix}"
    if suffix == "sav":
        pyreadstat.write_sav(frame, path)
    elif suffix == "dta":
        frame.to_stata(path, write_index=False)
    elif suffix == "csv":
        frame.to_csv(path, index=False)
    else:
        frame.to_parquet(path, index=False)
    raw = path.read_bytes()
    record = {"artifact_id": "raw", "path": path.name, "sha256": hashlib.sha256(raw).hexdigest(),
              "artifact_type": "raw_data", "step": "import", "inputs": [], "config_hash": "", "code_version": "1"}
    (run / "artifacts_index.json").write_text(json.dumps({"schema_version": 1, "artifacts": [record]}))
    with open_pinned_run_directory(tmp_path, run.name) as pinned:
        batch = read_registered_columns(pinned, "raw", ["group", "x"], labels={"user_missing_values": {"x": [-99]}})
    assert list(batch.columns) == ["group", "x"]
    np.testing.assert_equal(batch.columns["x"].values, frame.x.to_numpy())
    assert batch.columns["x"].validity.tobytes() == b'\x09'
    assert batch.columns["group"].levels == ("b", "a")
    assert batch.source_sha256 == record["sha256"]
    positions, metadata = batch.sample(["x"])
    np.testing.assert_array_equal(positions, [0, 3])
    header = b'{"dtype":"<i8","shape":[2],"version":"numpy-bytes.v1"}\0'
    assert metadata["positions_sha256"] == hashlib.sha256(header + positions.astype("<i8").tobytes()).hexdigest()
    assert batch.sample(["group"])[1]["retained_count"] == 4


@pytest.mark.parametrize("fmt", ["parquet", "csv", "dta", "sav"])
def test_columnar_exports_read_back(tmp_path, fmt):
    from workbench.tabular_io import prepare_export, write_prepared

    frame = pd.DataFrame({"x": [1., -99., 3.], "g": ["b", "a", "b"]})
    labels = {"user_missing_values": {"x": [-99]}}
    path = tmp_path / f"data.{fmt}"
    write_prepared(prepare_export(frame, labels, fmt), path)
    reader = {"parquet": pd.read_parquet, "csv": pd.read_csv, "dta": pd.read_stata,
              "sav": lambda p: pyreadstat.read_sav(p)[0]}[fmt]
    actual = reader(path)
    np.testing.assert_equal(actual.x.to_numpy(), [1., np.nan, 3.])
    assert actual.g.to_list() == ["b", "a", "b"]


def test_registered_live_frame_uses_existing_identity_and_preserves_nullable_types():
    frame = pd.DataFrame({"big": pd.array([2**60 + 3, None], dtype="Int64"),
                          "group": pd.Categorical(["z", None], categories=["a", "z"], ordered=True)})
    batch = columns_from_registered_frame(Registration("1"), "raw", frame, ["big", "group"])
    assert batch.columns["big"].values.dtype == np.int64
    assert batch.columns["big"].values[0] == 2**60 + 3
    assert batch.columns["group"].levels == ("a", "z")
    assert batch.columns["group"].ordered
    assert batch.columns["big"].validity.tobytes() == b'\x01'
    assert batch.sample(["big", "group"])[0].tolist() == [0]
    assert not batch.columns["big"].values.flags.writeable


def test_verified_native_bitmap_and_position_abi():
    from workbench.data_v2 import bitmaps
    native = bitmaps.library()
    if native is None:
        pytest.skip("optional native/data_core build absent")
    rng = np.random.default_rng(141)
    for length in (0, 1, 7, 8, 9, 64, 127):
        flags = rng.integers(0, 2, length, dtype=np.uint8)
        packed = bitmaps.pack(flags.astype(bool))
        np.testing.assert_array_equal(packed, np.packbits(flags, bitorder="little"))
        np.testing.assert_array_equal(bitmaps.positions(packed, length), np.flatnonzero(flags))


def test_declared_labels_preserve_numeric_codes_and_user_missing():
    labels = {"value_labels": {"group": {"2": "Control", "7": "Treated"}},
              "user_missing_values": {"group": [{"low": 90, "high": 99}]}}
    batch = columns_from_registered_frame(Registration("2"), "raw", pd.DataFrame({"group": [7, 2, 96]}),
                                          ["group"], labels=labels)
    column = batch.columns["group"]
    assert dict(column.value_labels) == labels["value_labels"]["group"]
    np.testing.assert_array_equal(column.values, [7, 2, 96])
    assert column.validity.tobytes() == b"\x03"


def test_sample_rejects_untyped_names_and_complex_estimation_columns():
    frame = pd.DataFrame({"x": [np.nan], "unsupported": [1 + 2j]})
    batch = columns_from_registered_frame(Registration("3"), "raw", frame, ["x"])
    with pytest.raises(ValueError, match="column names"):
        batch.sample("x")
    with pytest.raises(ValueError, match="complex"):
        columns_from_registered_frame(Registration("3"), "raw", frame, ["unsupported"])
    assert batch.sample(["x"])[1]["retained_count"] == 0


@pytest.mark.parametrize("arrow_type, raw", [
    (pa.bool_(), [True, None, False]),
    (pa.timestamp("us", tz="America/New_York"), [10, None, -2]),
    (pa.duration("ms"), [10, None, -2]),
    (pa.date32(), [1, None, -2]),
    (pa.time32("ms"), [86_399_999, None, 0]),
    (pa.time64("ns"), [86_399_999_999_999, None, 1]),
])
def test_projected_arrow_scalars_retain_values_and_validity(tmp_path, arrow_type, raw):
    path = tmp_path / "typed.parquet"
    values = pa.array(raw, type=arrow_type)
    pd.DataFrame({"x": pd.Series(values, dtype=pd.ArrowDtype(arrow_type))}).to_parquet(path, index=False)
    batch = projected(path, ["x"])
    column = batch.columns["x"]
    assert column.logical_type == str(pd.ArrowDtype(arrow_type))
    assert column.levels is None
    assert column.values.dtype == (np.bool_ if pa.types.is_boolean(arrow_type) else np.int64)
    np.testing.assert_array_equal(column.values[[0, 2]], [raw[0], raw[2]])
    np.testing.assert_array_equal(batch.sample(["x"])[0], [0, 2])


@pytest.mark.parametrize("arrow_type, low, high", [
    (pa.int64(), -(2**63) + 1, 2**63 - 1),
    (pa.uint64(), 2**63 + 1, 2**64 - 1),
])
def test_external_parquet_nullable_integer_precision_across_row_groups(tmp_path, arrow_type, low, high):
    path = tmp_path / "integers.parquet"
    values = pa.array([high, None, None, None, low, high - 1], type=arrow_type)
    group_ids = pa.array(range(len(values)), type=arrow_type)
    pq.write_table(pa.table({"x": values, "group": group_ids}), path, row_group_size=2)
    reference = pq.read_table(path).column("x")
    assert reference.num_chunks == 3
    batch = projected(path, ["group", "x"])
    assert batch.columns["group"].logical_type == str(np.dtype(arrow_type.to_pandas_dtype()))
    column = batch.columns["x"]
    assert column.values.dtype == np.dtype(arrow_type.to_pandas_dtype())
    positions, _ = batch.sample(["x"])
    assert positions.tolist() == [0, 4, 5]
    assert column.values[positions].tolist() == reference.drop_null().to_pylist()


def test_bounded_distinct_native_borrows_values_and_preserves_numeric_equality(monkeypatch):
    lib = bitmaps.library()
    if lib is None:
        pytest.skip('optional native/data_core build absent')
    count = Mock(wraps=lib.arboris_data_distinct3)
    monkeypatch.setattr(lib, 'arboris_data_distinct3', count)
    for series in (pd.Series([], dtype=float), pd.Series([np.nan, np.nan]),
                   pd.Series([-0., 0., np.nan]), pd.Series([np.inf, -np.inf, np.nan]),
                   pd.Series([2**60, 2**60 + 1, 2**60 + 2], dtype=np.int64),
                   pd.Series([2**64 - 1, 0], dtype=np.uint64), pd.Series([1., 2., 3., 4.])):
        count.reset_mock()
        assert bounded_distinct_count(series) == min(series.nunique(dropna=True), 3)
        count.assert_called_once_with(series.to_numpy().ctypes.data, len(series), int(series.dtype.kind == 'f'))


def test_non_contiguous_extension_and_unbuilt_columns_use_one_pandas_count(monkeypatch):
    for series in (pd.Series(np.arange(10)[::2], copy=False), pd.Series([pd.NA, 2, 3], dtype='Int64'),
                   pd.Series([1, 2, 3, 4], dtype=np.float32), pd.Series([1, 2, 3, 4])):
        if series.dtype == np.dtype('int64') and series.to_numpy().flags.c_contiguous:
            monkeypatch.setattr(bitmaps, 'library', lambda: None)
        expected = min(series.nunique(), 3)
        count = Mock(wraps=series.nunique)
        monkeypatch.setattr(series, 'nunique', count)
        assert bounded_distinct_count(series) == expected
        count.assert_called_once_with(dropna=True)


def test_native_distinct_errors_are_not_silently_recounted(monkeypatch):
    lib = Mock()
    lib.arboris_data_distinct3.return_value = -1
    monkeypatch.setattr(bitmaps, 'library', lambda: lib)
    with pytest.raises(ValueError, match='distinct'):
        bounded_distinct_count(pd.Series([1., 2.]))


def test_workflow_checks_numeric_columns_once_and_publishes_limits(monkeypatch):
    from workbench import statistical_test_causal_direction as direction
    from workbench.agent.protocol import step_vocabulary_lines

    count = Mock(wraps=bounded_distinct_count)
    monkeypatch.setattr(direction, "bounded_distinct_count", count)
    frame = pd.DataFrame({"a": [1., 2., 3.], "b": [8, 4, 2], "c": [0, 1, 0]})
    direction.check_columns(frame, ["a", "b"])
    assert direction.left_out_candidates(frame, ["a", "b"])["left_out_count"] == 0
    assert count.call_count == 3
    assert direction.CAUSAL_DIRECTION_SUMMARY in step_vocabulary_lines()


def test_registered_frame_borrows_validity_buffer_at_native_boundary(monkeypatch):
    native = bitmaps.library()
    if native is None:
        pytest.skip("optional native/data_core build absent")
    pack = bitmaps.pack
    native_pack = native.arboris_data_pack
    sources, received = [], []

    def capture_source(valid):
        sources.append(valid)
        return pack(valid)

    def capture_native(address, rows, output, length):
        received.append((address, rows))
        return native_pack(address, rows, output, length)

    monkeypatch.setattr(bitmaps, "pack", capture_source)
    monkeypatch.setattr(native, "arboris_data_pack", capture_native)
    record = {"artifact_id": "raw", "sha256": "0" * 64}
    pinned = SimpleNamespace(lmm_source_record=lambda *, artifact_id: record)
    frame = pd.DataFrame({"x": [1, None, 99, 2, None, 3, 4, 5, 6]})
    result = columns_from_registered_frame(pinned, "raw", frame, ["x"],
                                           labels={"user_missing_values": {"x": [99]}})
    assert result.columns["x"].validity.tobytes() == bytes([0xe9, 0x01])
    assert received == [(sources[0].ctypes.data, len(frame))]


@pytest.mark.parametrize("use_native", [True, False])
def test_readonly_noncanonical_bool_bit_order_and_padding(monkeypatch, use_native):
    if use_native and bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    if not use_native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    raw = np.array([255, 0, 128, 2, 1, 0, 7, 32, 128] * 9, dtype=np.uint8)
    raw.flags.writeable = False
    for flags in (raw, raw[::-2], raw[:0]):
        expected = np.packbits(flags != 0, bitorder="little")
        actual = bitmaps.pack(flags.view(np.bool_))
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("fmt", ["sav", "zsav", "dta"])
def test_projected_source_uses_embedded_labels_from_a_single_decode(tmp_path, monkeypatch, fmt):
    run = tmp_path / "run_1"
    run.mkdir()
    path = run / f"data.{fmt}"
    frame = pd.DataFrame({"unused": [1, 2, 3, 4, 5], "x": [1., 95., np.nan, 2., 0.]})
    value_labels = {"x": {1: "yes", 2: "no", 0: "zero", 17: ""}}
    if fmt == "dta":
        pyreadstat.write_dta(frame, path, variable_value_labels=value_labels)
    else:
        pyreadstat.write_sav(frame, path, variable_value_labels=value_labels,
                             missing_ranges={"x": [{"lo": 90., "hi": 99.}, 0]}, compress=fmt == "zsav")
    legacy_labels = tabular_io.read_statistical_labels(path, fmt)
    legacy = tabular_io.read_table(path)["x"]
    valid = legacy.notna()
    if fmt != "dta":
        valid &= ~code_mask(legacy, legacy_labels["user_missing_values"]["x"])
    record = {"artifact_id": "raw", "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "artifact_type": "raw_data", "step": "import", "inputs": [], "config_hash": "", "code_version": "1"}
    (run / "artifacts_index.json").write_text(json.dumps({"schema_version": 1, "artifacts": [record]}))
    calls = []
    decode = tabular_io._read_native

    def counted(*args, **kwargs):
        calls.append(kwargs)
        return decode(*args, **kwargs)

    monkeypatch.setattr(tabular_io, "_read_native", counted)
    with open_pinned_run_directory(tmp_path, run.name) as pinned:
        batch = read_registered_columns(pinned, "raw", ["x"])
        decodes = [kw for kw in calls if not kw.get("metadataonly")]
        assert len(decodes) == 1 and decodes[0]["usecols"] == ["x"]
        assert not decodes[0].get("disable_datetime_conversion")
        np.testing.assert_array_equal(batch.sample(["x"])[0], np.flatnonzero(valid))
        assert dict(batch.columns["x"].value_labels) == legacy_labels["value_labels"]["x"]
        np.testing.assert_array_equal(batch.columns["x"].values, legacy.values)
        assert batch.columns["x"].value_labels["0"] == "zero"
        assert "17" not in batch.columns["x"].value_labels
        declared = read_registered_columns(pinned, "raw", ["x"], labels=legacy_labels)
        assert batch.sample(["x"])[1] == declared.sample(["x"])[1]
        cleared = read_registered_columns(pinned, "raw", ["x"], labels={})
        assert dict(cleared.columns["x"].value_labels) == {}
        np.testing.assert_array_equal(cleared.sample(["x"])[0], [0, 1, 3, 4])


@pytest.mark.parametrize("labels", [None, {}])
def test_dta_all_missing_integer_projection_stays_numeric(tmp_path, labels):
    path = tmp_path / "all_missing.dta"
    frame = pd.DataFrame({name: pd.array([None, None], dtype=name)
                          for name in ("Int8", "Int16", "Int32")})
    frame.to_stata(path, write_index=False, version=118)
    reference = pd.read_stata(path)
    raw = path.read_bytes()

    class Snapshot:
        def read_lmm_analysis_source(self, *, artifact_id):
            return {"artifact_id": artifact_id, "path": path.name,
                    "sha256": hashlib.sha256(raw).hexdigest()}, raw

    batch = read_registered_columns(Snapshot(), "raw", list(frame.columns), labels=labels)
    for name in frame:
        column = batch.columns[name]
        assert column.logical_type == str(reference[name].dtype)
        assert column.levels is None
        np.testing.assert_equal(column.values, reference[name].to_numpy())
        assert batch.sample([name])[0].size == 0


@pytest.mark.parametrize("compressed", [False, True])
def test_spss_temporal_missing_compares_raw_seconds_and_preserves_display(tmp_path, monkeypatch, compressed):
    base = 13797302400
    seconds = [base-1, base, base+.25, base+3600, base+86400, None, -.125, .0000025, .9999999]
    formats = {"d": "DATE11", "ad": "ADATE10", "ed": "EDATE10", "jd": "JDATE7", "sd": "SDATE10",
               "dt": "DATETIME26.6", "ym": "YMDHMS23.4", "tm": "TIME16.6", "dur": "DTIME18.6",
               "number": "F20.2", "empty": "DATETIME26.6"}
    frame = pd.DataFrame({k: seconds for k in formats})
    frame["empty"] = np.nan
    path = tmp_path / ("test.zsav" if compressed else "test.sav")
    pyreadstat.write_sav(frame, path, compress=compressed, variable_format=formats,
                         missing_ranges={"d": [{"lo": base, "hi": base+.5}], "dt": [base+.25]},
                         variable_value_labels={"d": {base: "midnight", base+3600: "one hour"}})
    display, _ = pyreadstat.read_sav(path, user_missing=True)
    reference, _ = pyreadstat.read_sav(path, user_missing=False)
    raw = path.read_bytes()
    record = {"artifact_id": "r", "path": path.name, "sha256": hashlib.sha256(raw).hexdigest()}

    class Snapshot:
        def lmm_source_record(self, *, artifact_id):
            return record

        def read_lmm_analysis_source(self, *, artifact_id):
            return record, raw

    from workbench.data_v2 import columns_from_registered_frame
    expected_display = columns_from_registered_frame(Snapshot(), "r", display, list(formats))
    calls = []
    decode = tabular_io._read_native

    def counted(*args, **kwargs):
        calls.append(kwargs)
        return decode(*args, **kwargs)

    monkeypatch.setattr(tabular_io, "_read_native", counted)
    projected = read_registered_columns(Snapshot(), "r", list(formats))
    reads = [kw for kw in calls if not kw.get("metadataonly")]
    assert len(reads) == 1 and reads[0]["disable_datetime_conversion"]
    for name in formats:
        col, original = projected.columns[name], expected_display.columns[name]
        assert (col.logical_type, col.levels) == (original.logical_type, original.levels)
        np.testing.assert_equal(col.values, original.values)
        assert projected.sample([name])[0].tolist() == np.flatnonzero(reference[name].notna()).tolist()
    assert dict(projected.columns["d"].value_labels) == {str(base): "midnight", str(base+3600): "one hour"}

    declared = {"user_missing_values": {"d": [{"low": base, "high": base+.5}]}}
    override = read_registered_columns(Snapshot(), "r", ["d"], labels=declared)
    assert override.sample(["d"])[0].tolist() == projected.sample(["d"])[0].tolist()
    text_and_numeric = {"user_missing_values": {"d": [base, "2020-01-03"]}}
    mixed = read_registered_columns(Snapshot(), "r", ["d"], labels=text_and_numeric)
    assert mixed.sample(["d"])[0].tolist() == [0, 2, 3, 6, 7, 8]
    calls.clear()
    cleared = read_registered_columns(Snapshot(), "r", ["d"], labels={})
    assert cleared.sample(["d"])[0].tolist() == np.flatnonzero(display.d.notna()).tolist()
    assert len(calls) == 1 and not calls[0].get("disable_datetime_conversion")

    monkeypatch.setattr(pyreadstat, "__version__", "unverified")
    with pytest.raises(tabular_io.StatisticalFileError, match="verified pyreadstat"):
        read_registered_columns(Snapshot(), "r", ["d"])
