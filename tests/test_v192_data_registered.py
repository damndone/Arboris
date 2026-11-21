"""External writers exercise projected data as an estimator would see it."""
import hashlib
import json

import numpy as np
import pandas as pd
import pyreadstat
import pytest


@pytest.mark.parametrize("suffix", ["csv", "parquet", "sav", "dta"])
def test_registered_projection_and_sample(tmp_path, suffix):
    from workbench.data_v2 import read_registered_columns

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
    from workbench.data_v2 import columns_from_registered_frame

    frame = pd.DataFrame({"big": pd.array([2**60 + 3, None], dtype="Int64"),
                          "group": pd.Categorical(["z", None], categories=["a", "z"], ordered=True)})
    class Registration:
        def lmm_source_record(self, *, artifact_id):
            return {"sha256": "1" * 64, "artifact_id": artifact_id}

    batch = columns_from_registered_frame(Registration(), "raw", frame, ["big", "group"])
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
    from workbench.data_v2 import columns_from_registered_frame

    class Registration:
        def lmm_source_record(self, *, artifact_id):
            return {"artifact_id": artifact_id, "sha256": "2" * 64}

    labels = {"value_labels": {"group": {"2": "Control", "7": "Treated"}},
              "user_missing_values": {"group": [{"low": 90, "high": 99}]}}
    batch = columns_from_registered_frame(Registration(), "raw", pd.DataFrame({"group": [7, 2, 96]}),
                                          ["group"], labels=labels)
    column = batch.columns["group"]
    assert dict(column.value_labels) == labels["value_labels"]["group"]
    np.testing.assert_array_equal(column.values, [7, 2, 96])
    assert column.validity.tobytes() == b"\x03"


def test_sample_rejects_untyped_names_and_complex_estimation_columns():
    from workbench.data_v2 import columns_from_registered_frame

    class Registration:
        def lmm_source_record(self, *, artifact_id):
            return {"artifact_id": artifact_id, "sha256": "3" * 64}

    frame = pd.DataFrame({"x": [np.nan], "unsupported": [1 + 2j]})
    batch = columns_from_registered_frame(Registration(), "raw", frame, ["x"])
    with pytest.raises(ValueError, match="column names"):
        batch.sample("x")
    with pytest.raises(ValueError, match="complex"):
        columns_from_registered_frame(Registration(), "raw", frame, ["unsupported"])
    assert batch.sample(["x"])[1]["retained_count"] == 0
