import hashlib
import os

import pandas as pd
import pytest

from workbench.contracts.model.inference_kernel import estimation_rows_fingerprint
from workbench.postestimation.core import PostestimationRefusal
from workbench.postestimation.parquet_sample import visit_parquet_sample


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "sample.parquet"
    x = pd.Series(range(4200), dtype=float)
    frame = pd.DataFrame({"ignored": x + 1, "x": x, "y": x % 2})
    frame.loc[900:2200, "x"] = float("nan")
    frame.attrs["variable_labels"] = {"x": "Income", "y": "Success", "ignored": "Age"}
    frame.to_parquet(path, index=False, row_group_size=1300)
    expected = frame[["y", "x"]].dropna()
    kernel = {"nobs": len(expected), "estimation_sample_fingerprint": estimation_rows_fingerprint(expected.index)}
    return path, hashlib.sha256(path.read_bytes()).hexdigest(), expected, kernel


def test_batches_keep_source_positions_order_and_labels(source):
    path, digest, expected, kernel = source
    batches = []
    labels, nobs = visit_parquet_sample(path, digest, ["y", "x"], kernel, batches.append)
    assert nobs == len(expected) and labels == expected.attrs["variable_labels"]
    assert all(0 < len(batch) <= 1024 and list(batch) == ["y", "x"] for batch in batches)
    pd.testing.assert_frame_equal(pd.concat(batches), expected)


def test_mismatch_refuses_before_returning_a_result(source):
    path, digest, _, kernel = source
    with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_CHANGED"):
        visit_parquet_sample(path, "0"*64, ["y", "x"], kernel, lambda batch: None)
    with pytest.raises(PostestimationRefusal, match="SAMPLE_UNVERIFIED"):
        visit_parquet_sample(path, digest, ["y", "x"], {**kernel, "nobs": 7}, lambda batch: None)


def test_concurrent_replacement_refuses_even_for_same_bytes(source):
    path, digest, _, kernel = source
    other = path.with_suffix(".replacement")
    other.write_bytes(path.read_bytes())

    def replace_on_first_batch(batch):
        if other.exists():
            os.replace(other, path)

    with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_CHANGED"):
        visit_parquet_sample(path, digest, ["y", "x"], kernel, replace_on_first_batch)


def test_skipped_column_bytes_are_still_authenticated(source):
    import pyarrow.parquet as pq

    path, digest, _, kernel = source
    first = pq.read_metadata(path).row_group(0).column(0)
    assert first.path_in_schema == "ignored"
    offset = first.data_page_offset + 9
    with path.open("r+b") as stream:
        stream.seek(offset)
        old = stream.read(1)
        stream.seek(offset)
        stream.write(bytes([old[0] ^ 1]))
    with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_CHANGED"):
        visit_parquet_sample(path, digest, ["y", "x"], kernel, lambda batch: None)


def test_data_region_is_read_exactly_once(source, monkeypatch):
    import pyarrow.parquet as pq

    path, digest, _, kernel = source
    footer_start = path.stat().st_size - pq.read_metadata(path).serialized_size - 8
    reads = []
    original = type(path).open

    class Traced:
        def __init__(self, handle):
            self.handle = handle

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def read(self, size):
            start = self.handle.tell()
            block = self.handle.read(size)
            if start < footer_start:
                reads.append((start, self.handle.tell()))
            return block

    monkeypatch.setattr(type(path), "open", lambda target, *args: Traced(original(target, *args)))
    visit_parquet_sample(path, digest, ["y", "x"], kernel, lambda batch: None)
    assert reads[0][0] == 0 and reads[-1][1] == footer_start
    assert all(end == following for (_, end), (following, _) in zip(reads, reads[1:]))
