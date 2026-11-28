import hashlib
import json

import numpy as np
import pandas as pd
import pyreadstat
import pytest

from workbench import tabular_io
from workbench.data_v2 import read_registered_columns
from workbench.services.pinned_run_directory import open_pinned_run_directory
from workbench.user_missing import code_mask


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
