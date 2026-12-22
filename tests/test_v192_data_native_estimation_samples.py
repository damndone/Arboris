import json

import numpy as np
import pandas as pd
import pytest

from workbench.artifacts import initialize_artifact_index, register_artifact
from workbench.contracts.model.inference_kernel import estimation_rows_fingerprint, kernel_artifact_id, kernel_relative_path
from workbench.postestimation.comparison_data import completed_model_sample
from workbench.postestimation.core import PostestimationRefusal
from workbench.postestimation.estimation_data import estimation_design


def _owner(root, frame):
    expected = frame[["y", "x"]].dropna()
    kernel = {
        "model_id": "sample", "model_type": "logit", "param_names": ["Intercept", "x"], "nobs": len(expected),
        "estimation_sample_fingerprint": estimation_rows_fingerprint(expected.index),
    }
    initialize_artifact_index(root)
    for artifact_id, kind, name, payload in [
        (kernel_artifact_id("sample"), "inference_kernel", kernel_relative_path("sample"), kernel),
        ("sample", "model_result", "model_results/sample.json", {"model_id": "sample"}),
        ("diagnostic_summary", "metadata", "diagnostic_summary.json", {"model_identity": {"x_variables": ["x"], "y_variable": "y"}}),
        ("processed", "processed_data", "data.parquet", frame.to_parquet()),
    ]:
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        path.write_bytes(raw)
        register_artifact(root, artifact_id, path, kind, "econometrics", [])
    (root / "run_manifest.json").write_text(json.dumps({"status": "completed"}))
    return kernel, expected


@pytest.mark.parametrize("index", [pd.RangeIndex(4, 12, 2), pd.Index(["a", "a", "b", "c"], name="id")])
def test_n56_project_only_model_inputs_without_changing_verified_rows(index, tmp_path, monkeypatch):
    frame = pd.DataFrame({"x": [-0., 1., np.nan, 3.], "ignore": [None] * 4, "y": [0., 1., 1., np.nan]}, index=index)
    frame.attrs["variable_labels"] = {"x": "Value"}
    kernel, expected = _owner(tmp_path, frame)
    read = pd.read_parquet
    requests = []

    def record(*args, **kwargs):
        requests.append(kwargs.get("columns"))
        return read(*args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", record)
    _, sample, _ = completed_model_sample(tmp_path, kernel)
    pd.testing.assert_frame_equal(sample, expected, check_exact=True)
    assert sample.attrs == frame.attrs
    design = estimation_design(tmp_path, kernel)
    assert design["x"].tobytes() == expected.x.to_numpy().tobytes()
    assert np.array_equal(design["Intercept"], np.ones(len(expected)))
    if isinstance(index, pd.RangeIndex):
        assert requests == [["y", "x"], ["y", "x"]], "Project the authenticated snapshot before decoding unused columns"


def test_model_sample_refuses_an_untyped_kernel_even_with_the_right_hash(tmp_path):
    kernel, _ = _owner(tmp_path, pd.DataFrame({"x": [1.], "y": [1.]}))
    path = tmp_path / "artifacts_index.json"
    index = json.loads(path.read_bytes())
    for entry in index["artifacts"]:
        entry.pop("artifact_id")
        entry["artifact_type"] = "processed_data"
    path.write_text(json.dumps(index))
    with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_UNAVAILABLE"):
        completed_model_sample(tmp_path, kernel)


def test_n56_preserve_refusals_and_authenticate_all_bytes(tmp_path):
    kernel, _ = _owner(tmp_path, pd.DataFrame({"x": [1.], "y": [np.nan], "unused": [9.]}))
    assert completed_model_sample(tmp_path, kernel)[1].empty
    with pytest.raises(PostestimationRefusal, match="TRANSFORMED_TERM"):
        estimation_design(tmp_path, dict(kernel, param_names=["x2"]))
    with pytest.raises(PostestimationRefusal, match="DIFFERENT_SAMPLES"):
        estimation_design(tmp_path, dict(kernel, estimation_sample_fingerprint="rows-sha256:different"))
    pd.DataFrame({"x": [1.], "y": [np.nan], "unused": [8.]}).to_parquet(tmp_path / "data.parquet")
    for read in (estimation_design, completed_model_sample):
        with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_CHANGED"):
            read(tmp_path, kernel)


@pytest.mark.parametrize("index", [
    pd.Index(["冰", "line\n", None] * 690),
    pd.RangeIndex(0),
    pd.RangeIndex(-7, 2050),
    pd.RangeIndex(2**63 - 4, 2**63),
    pd.RangeIndex(2**63, 2**63 + 3),
    pd.RangeIndex(10, -30, -2),
    pd.Index(np.tile([-(2**63), 0, -1, 2**63 - 1, 0], 500)),
    pd.Index(np.arange(2050, dtype=np.int64)[::2]),
    pd.Index(['q"\\', "中文", "line\nbreak", None, 1.5, 4]),
])
def test_n57_exact_digest_with_and_without_native_build(index, monkeypatch):
    from workbench import native_io
    from workbench.postestimation.parquet_sample import sample_fingerprint

    expected = estimation_rows_fingerprint(list(index))
    assert sample_fingerprint(index) == expected
    assert sample_fingerprint(iter(index)) == expected
    monkeypatch.setattr(native_io, "module", lambda: None)
    assert sample_fingerprint(index) == expected


def test_n57_keep_position_order_repeats_and_native_errors(monkeypatch):
    from workbench import native_io
    from workbench.postestimation.parquet_sample import sample_fingerprint

    labels = pd.Index([-(2**63), -8, 0, 2**63 - 1])
    positions = np.tile([3, 2, 2, 0], 300)
    assert sample_fingerprint(labels, positions) == estimation_rows_fingerprint(labels.take(positions))

    class FailedWriter:
        @staticmethod
        def integer_labels(values):
            raise RuntimeError("encoding failed")

    monkeypatch.setattr(native_io, "module", lambda: FailedWriter())
    with pytest.raises(RuntimeError, match="encoding failed"):
        sample_fingerprint(labels)
