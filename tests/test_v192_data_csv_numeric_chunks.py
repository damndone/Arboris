"""The CSV download writer widens narrow integers only for the current output chunk."""

import numpy as np
import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from tests.test_export_source_reuse import exported_file
from workbench import native_io
from workbench.artifacts import write_json
from workbench.services.data_export import export_dataset


def test_csv_widened_integer_buffers_bound_to_encoded_chunk(tmp_path, monkeypatch):
    rows = 50_003
    frame = pd.DataFrame({
        "signed": np.resize(np.array([-128, 0, 127], dtype=np.int8), rows),
        "unsigned": np.resize(np.array([0, 65535], dtype=np.uint16), rows),
        "flag": np.arange(rows) % 2 == 0,
        "text": np.resize(["a,b", '"报价"', "line\nbreak"], rows),
    })
    native = native_io.module()
    if native is None:
        pytest.skip("requires native/io_writers/build.py")
    project, run_id, _ = _source_project(tmp_path, frame)
    run = project / "runs" / run_id
    write_json(run / "data.schema.json", {"dtypes": {"signed": "int8", "unsigned": "uint16"}})
    write_json(run / "run_inputs.json", {"form": {}})
    encode = native.csv_rows
    buffers = []

    def observe(specs, start, stop, count, terminator):
        if specs[0][0] == "i":
            sizes = []
            for kind, values in specs[:2]:
                assert kind in {"i", "u"}
                while isinstance(values.base, np.ndarray):
                    values = values.base
                sizes.append(values.nbytes)
            buffers.append((count, sum(sizes)))
        return encode(specs, start, stop, count, terminator)

    monkeypatch.setattr(native, "csv_rows", observe)
    result = export_dataset(project, run_id, "stage:source", "csv")
    assert exported_file(run, result).read_bytes() == (run / "data.csv").read_bytes()
    assert len(buffers) > 1
    assert sum(count for count, _ in buffers) == rows
    assert all(size == count * 2 * 8 for count, size in buffers), buffers
