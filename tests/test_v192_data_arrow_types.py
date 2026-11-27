"""Projected Parquet scalars keep their logical type and physical units."""
import hashlib

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from workbench.data_v2 import read_registered_columns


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
    content = path.read_bytes()
    record = {"artifact_id": "raw", "path": path.name, "sha256": hashlib.sha256(content).hexdigest()}

    class Snapshot:
        def read_lmm_analysis_source(self, *, artifact_id):
            assert artifact_id == "raw"
            return record, content

    batch = read_registered_columns(Snapshot(), "raw", ["x"])
    column = batch.columns["x"]
    assert column.logical_type == str(pd.ArrowDtype(arrow_type))
    assert column.levels is None
    assert column.values.dtype == (np.bool_ if pa.types.is_boolean(arrow_type) else np.int64)
    np.testing.assert_array_equal(column.values[[0, 2]], [raw[0], raw[2]])
    np.testing.assert_array_equal(batch.sample(["x"])[0], [0, 2])
