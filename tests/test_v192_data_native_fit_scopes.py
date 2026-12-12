import numpy as np
import pandas as pd

from workbench import imputation
from workbench.projects import create_project, create_run


def _run_root(tmp_path):
    return create_run(create_project(tmp_path, "scope").root, mode="auto").root


def test_n46_count_missing_cells_once_and_block_unimputable_columns(monkeypatch, tmp_path):
    frame = pd.DataFrame({
        "x": [1., 2., np.nan, 4., 5.], "y": [2., np.nan, 6., 8., 10.],
        "sparse": [1., np.nan, np.nan, np.nan, 5.], "text": ["a", None, "x", "b", "c"],
    })
    count = imputation.missing_count
    seen = []

    def record(series):
        seen.append(series.name)
        return count(series)

    monkeypatch.setattr(imputation, "missing_count", record)
    summary = imputation.run_mice_imputation(frame, _run_root(tmp_path), [*frame, "x", "absent"], m=2)
    assert seen == list(frame)
    assert summary["rows_imputed"] == 2
    assert summary["failure_reason"] == "MICE_COLUMN_NOT_IMPUTABLE"
    assert summary["remaining_missing_columns"] == ["sparse", "text"]
    assert summary["persisted_datasets"] == 0


def test_n46_native_column_validation_rejects_nonfinite_replicate(monkeypatch, tmp_path):
    from statsmodels.imputation.mice import MICEData

    frame = pd.DataFrame({"x": [1., 2., np.nan, 4., 5.], "y": [2., 4., 6., 8., 10.]})
    root = _run_root(tmp_path)

    def inject_nonfinite(self):
        self.data = self.data.assign(y=np.inf)

    monkeypatch.setattr(MICEData, "update_all", inject_nonfinite)
    summary = imputation.run_mice_imputation(frame, root, list(frame), m=2, max_iter=1)
    assert summary["status"] == "skipped"
    assert summary["persisted_datasets"] == 0
    assert not list((root / "processed").glob("imputed_dataset*"))


def test_mixed_completion_requires_successful_finite_validation(monkeypatch, tmp_path):
    from statsmodels.imputation.mice import MICEData

    frame = pd.DataFrame({"x": [1., 2., np.nan, 4., 5.], "y": [2, 4, 6, 8, 10]})
    original = pd.DataFrame.to_numpy

    def reject_float_conversion(self, *args, **kwargs):
        if kwargs.get("dtype") is float and list(self) == ["x", "y"]:
            raise ValueError("unreadable completion")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MICEData, "update_all", lambda self: None)
    monkeypatch.setattr(pd.DataFrame, "to_numpy", reject_float_conversion)
    summary = imputation.run_mice_imputation(frame, _run_root(tmp_path), list(frame), m=2, max_iter=1)
    assert summary["status"] == "failed" and summary["persisted_datasets"] == 0
    assert "could not be checked" in summary["warnings"][-1]


def test_n47_retain_only_completed_columns_and_restore_exact_parquet_bytes(monkeypatch, tmp_path):
    from statsmodels.imputation.mice import MICEData

    root = _run_root(tmp_path)
    frame = pd.DataFrame({
        "unused": np.arange(5, dtype=float), "x": [1., 2., np.nan, 4., 5.],
        "name": ["a", "b", "c", "d", "e"], "y": [2., 4., 6., 8., 10.],
    })
    original = frame.copy()
    copy = pd.DataFrame.copy
    observed = []

    def guard(frame, deep=True):
        assert not deep or "unused" not in frame, "Retain only selected columns per MICE replicate"
        return copy(frame, deep=deep)

    def complete(self):
        self.data = self.data.assign(x=np.arange(5) + .75 + len(observed))
        observed.append(self.data)

    with monkeypatch.context() as patch:
        patch.setattr(MICEData, "update_all", complete)
        patch.setattr(pd.DataFrame, "copy", guard)
        summary = imputation.run_mice_imputation(frame, root, ["y", "x"], m=2, max_iter=1)
    assert summary["persisted_datasets"] == len(observed) == 2
    pd.testing.assert_frame_equal(original, frame, check_exact=True)
    for record, data in zip(summary["dataset_artifacts"], observed, strict=True):
        prior = frame.copy()
        prior.loc[:, ["y", "x"]] = data[["y", "x"]]
        assert (root / record["path"]).read_bytes() == prior.to_parquet(index=False)


def test_n47_no_dataset_on_late_failure(monkeypatch, tmp_path):
    from statsmodels.imputation.mice import MICEData

    root = _run_root(tmp_path)
    frame = pd.DataFrame({"x": [1., 2., np.nan, 4., 5.], "y": [2., 4., 6., 8., 10.]})
    calls = 0

    def fail_second(self):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ValueError("failed second replicate")

    monkeypatch.setattr(MICEData, "update_all", fail_second)
    summary = imputation.run_mice_imputation(frame, root, list(frame), m=2, max_iter=1)
    assert calls == 2 and summary["failure_reason"] == "MICE_COMPLETION_FAILED"
    assert summary["persisted_datasets"] == 0
    assert not list((root / "processed").glob("imputed_dataset*"))


def test_n48_dense_control_permutations_match_python_shuffle_bytes(monkeypatch):
    import random
    from workbench.predictive_research.controls import permuted_values

    for values in (
        np.array([2**60, 2**60 + 1, -6, 0]),
        np.array([np.nan, 1., -0., 0., np.inf, -np.inf]),
        np.array([0x7ff8000000000001, 0x7ff0000000000002, 0xfff8000000000000], dtype=np.uint64).view(np.float64),
    ):
        original = values.tobytes()
        target = pd.Series(values[::-1], name="value")
        expected = target.tolist()
        random.Random(17).shuffle(expected)
        with monkeypatch.context() as patch:
            patch.setattr(pd.Series, "tolist", lambda *_: pytest.fail("Shuffle dense data in a private buffer"))
            permuted = permuted_values(target, seed=17)
        assert pd.Series(expected).to_numpy().tobytes() == permuted.to_numpy().tobytes()
        assert values.tobytes() == original
        assert permuted.name == target.name and permuted.index.equals(target.index)


def test_n48_extension_controls_keep_pandas_inference_and_noise_matches_gaussian_draws():
    import random
    from workbench.predictive_research.controls import add_seeded_noise_feature, permuted_values

    series = pd.Series([10, None, 30], dtype="Int64")
    expected = series.tolist()
    random.Random(9).shuffle(expected)
    pd.testing.assert_series_equal(permuted_values(series, seed=9), pd.Series(expected))
    result = add_seeded_noise_feature(series.to_frame("x"), seed=7, column_name="z")
    rng = random.Random(7)
    assert result.frame.z.to_numpy().tobytes() == np.array([rng.gauss(0., 1.) for _ in series]).tobytes()
