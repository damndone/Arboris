import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, is_complete_key
from workbench.metadata import infer_schema


def test_n49_primary_candidates_keep_exact_nonmissing_keys(monkeypatch, tmp_path):
    frame = pd.DataFrame({
        "id": np.arange(40, dtype=np.int64) + 2**60,
        "missing": [np.nan] + list(range(39)),
        "zero": [-0., 0.] + list(range(1, 39)),
        "category": [4, 2] * 20,
        "sparse": [1., np.nan] * 20,
    })
    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Stop on invalid or ordered keys"))
        schema = infer_schema("dataset", {"source": frame}, tmp_path)
    assert schema.primary_key_candidates == ("id",)
    assert not is_complete_key(frame.id.iloc[:0])
    assert is_complete_key(pd.Series([np.inf, -np.inf, 0.]))
    assert is_complete_key(pd.Series(["a", "b"]))
    assert is_complete_key(pd.Series(np.roll(np.arange(40), 5)))
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert infer_schema("dataset", {"source": frame}, tmp_path).to_dict() == schema.to_dict()


def test_n49_invalid_native_counts_are_not_ignored(monkeypatch):
    broken = type("Broken", (), {"arboris_data_column_counts": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="column count"):
        is_complete_key(pd.Series([1, 2]))


def test_n50_exact_counts_across_bounded_ordered_and_unordered_columns():
    from workbench.data_v2 import observed_distinct_counts

    for series in (
        pd.Series([], dtype=float), pd.Series([np.nan, np.nan]), pd.Series([-0., 0., np.nan, np.inf, -np.inf]),
        pd.Series(["类", "类", None, "组"]), pd.Series([1, None, 2], dtype="Int64"),
        pd.Series(np.roll(np.arange(68, dtype=np.uint64), 4)),
        pd.Series([np.nan, *np.repeat(np.arange(42), 2), np.nan]),
        pd.Series(np.arange(64))[::2],
    ):
        assert observed_distinct_counts(series) == (series.notna().sum(), series.nunique())


def test_n50_view_and_report_share_counts_but_keep_declared_missing_policy(monkeypatch, tmp_path):
    from workbench.orchestrator._report_build import _build_descriptive_stats
    from workbench.services import dataset_view

    frame = pd.DataFrame({"id": np.arange(40), "score": [1., np.nan, 2., -99.] * 10})
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *_: ({"source_artifact_id": "raw"}, frame))
    monkeypatch.setattr(dataset_view, "run_labels", lambda *_: {"user_missing_values": {"score": [-99]}})

    def results():
        return dataset_view.dataset_variables(tmp_path, "run", "node"), _build_descriptive_stats(frame)

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Reuse observed and distinct counts"))
        view, report = results()
    score = view["variables"][1]
    assert (score["missing"], score["declared_missing_matches"], score["unique"], score["mean"]) == (10, 10, 3, 1.5)
    assert (report[1]["count"], report[1]["missing"], report[1]["unique_count"]) == (30, 10, 3)
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert results() == (view, report)


def test_n51_bounded_detection_respects_suggestive_names_missing_rows_and_limits(monkeypatch, tmp_path):
    from workbench.orchestrator import _column_checks as checks

    frame = pd.DataFrame({
        "group": [0, 1, 2] * 14, "group2": [0., 1.] * 21, "category": [1., 2., 3.] + [np.nan] * 39,
        "region": list(range(20)) * 2 + [0, 0], "codes": list(range(21)) * 2, "x": [0, 1, 2] * 14,
    })

    def classify():
        selected = checks._detect_categorical_x_vars(frame, list(frame))
        issues = []
        checks._check_categorical_candidates(frame, issues, tmp_path, selected)
        return selected, [issue["evidence"]["column"] for issue in issues]

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Only count past the category limit"))
            patch.setattr(pd.Series, "dropna", lambda *_a, **_k: pytest.fail("Do not copy present rows"))
        selected, issues = classify()
    assert selected == {"group", "region"}
    assert issues == ["group", "region", "group2", "category"]
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert classify() == (selected, issues)
    assert checks._detect_categorical_x_vars(pd.DataFrame({"x": ["a", "b", None, "a"]}), ["x"]) == {"x"}
    assert checks._detect_categorical_x_vars(pd.DataFrame({"x": [[1], None]}), ["x"]) == set()


def test_n51_dropped_column_causes_preserve_mixed_missing_levels(tmp_path):
    from workbench.orchestrator._column_checks import _check_dropped_variables

    frame = pd.DataFrame({"blank": [np.nan] * 3, "same": [-0., 0., np.nan], "pair": [1., np.nan, 2.]})
    dropped = _check_dropped_variables(
        [*frame, "absent"], [("fit", {"coefficients": {}})], frame, [], tmp_path,
    )
    assert [item["reason"] for item in dropped] == [
        "all_missing_after_cleaning", "zero_variance", "perfect_collinearity", "all_missing_after_cleaning",
    ]
