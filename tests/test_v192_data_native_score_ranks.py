import json

import numpy as np
import pandas as pd
import pytest

from workbench import native_ridge
from workbench.data_v2 import binary_score_ranks, bitmaps


def test_n78_rank_sum_and_inclusive_counts_match_tied_and_extreme_scores():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    scores = np.array([.5, -0., 1., .5, 0., np.finfo(float).max, -1., -.5, -.5])
    positive = np.array([True, False, True, True, True, False, False, False, True])
    cuts = [np.finfo(float).max, 1., .9, .5, 0., -0., -1., -2.]
    total, counts = binary_score_ranks(scores, positive, cuts)
    assert total == pd.Series(scores).rank(method="average").to_numpy()[positive].sum()
    for cut, pair in zip(cuts, counts, strict=True):
        assert tuple(pair) == ((scores[positive] >= cut).sum(), (scores[~positive] >= cut).sum())
    with pytest.raises(RuntimeError, match="threshold order"):
        binary_score_ranks(scores, positive, [0., 1.])
    assert binary_score_ranks(scores, positive, [np.nan]) is None


def test_n78_keep_classifier_metrics_exact_with_and_without_native_ranking(monkeypatch):
    y = np.array([0., 1., 1., 0., 1., 0.])
    cases = [np.array([0., -0., -1., 0., 2., 2.]), np.full(len(y), -0.), -2.]

    def evidence():
        return json.dumps([native_ridge._classification_metrics(y, x, 3) for x in cases])

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "rank", lambda *_args, **_kwargs: pytest.fail("Count average ranks within ties"))
        current = evidence()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert evidence() == current


def test_n79_exact_roc_and_pr_evidence_for_ties_and_interpolated_cuts(monkeypatch):
    from workbench.engine.packs.roc_diagnostics import curve

    scores = np.array([-.5, .25, -0., 0., -.5, 1., .125, 1., .25])
    labels = np.array([1, 0, 1, 0, 1, 0, 1, 0, 1])
    for policy in ("unique_scores", "quantile_grid"):
        options = dict(positive_label=1, threshold_policy=policy, quantile_grid_size=7)
        with monkeypatch.context() as patch:
            if bitmaps.library() is not None:
                patch.setattr(curve, "_reference_rank_sum", lambda *_: pytest.fail("Share ranks and threshold counts"))
            result = curve.run_roc_curve(labels, scores, **options)
        with monkeypatch.context() as patch:
            patch.setattr(bitmaps, "library", lambda: None)
            reference = curve.run_roc_curve(labels, scores, **options)
        assert json.dumps(result) == json.dumps(reference)
        for point in result["result"]["threshold_evidence"]:
            cut = point["threshold"]
            chosen = scores >= cut if cut is not None else np.full(len(labels), point["threshold_role"] == "below_min")
            assert point["confusion_counts"] == dict(
                tp=sum(chosen & (labels == 1)), fp=sum(chosen & (labels == 0)),
                tn=sum(~chosen & (labels == 0)), fn=sum(~chosen & (labels == 1)),
            )


def test_n79_output_limit_applies_before_rank_or_threshold_traversal(monkeypatch):
    from workbench.engine.packs.roc_diagnostics import curve
    from workbench.engine.packs.roc_diagnostics.errors import RocDiagnosticsPackError

    monkeypatch.setattr(curve, "binary_score_ranks", lambda *_: pytest.fail("Keep the threshold budget ahead of ranking"))
    with pytest.raises(RocDiagnosticsPackError, match="max_thresholds"):
        curve.run_roc_curve([0, 1, 0], [1., 2., 3.], positive_label=1, max_thresholds=4)


def test_n80_drop_paired_missing_rows_before_score_validation_and_preserve_order(monkeypatch):
    from workbench.engine.packs.roc_diagnostics import common

    def validate(policy):
        return common._validate_inputs(
            iter([None, "yes", "no", "yes", pd.NA, "no"]), iter([False, .4, np.nan, .8, "ignored", .2]),
            positive_label="yes", score_semantics="probability", missing_policy=policy,
        )

    with pytest.raises(common.RocDiagnosticsPackError) as error:
        validate("reject")
    assert error.value.reason_code == "ROC_DIAGNOSTICS_MISSING_VALUE"
    monkeypatch.setattr(common, "set", lambda *_: pytest.fail("Use one paired mask for both inputs"), raising=False)
    prepared = validate("drop_explicit")
    assert prepared.missing_metadata == dict(missing_policy="drop_explicit", n_input=6, n_used=3, dropped_count=3)
    assert np.array_equal(prepared.y_binary, [1, 1, 0]) and np.array_equal(prepared.scores, [.4, .8, .2])


def test_n80_keep_scalar_log_values_and_numpy_reduction_without_lists():
    import math
    from workbench.engine.packs.roc_diagnostics.common import _probability_metrics

    class NoList(np.ndarray):
        def tolist(self):
            pytest.fail("Iterate typed buffers directly for the existing scalar logarithms")

    y = np.tile(np.array([0, 1, 1, 0], dtype=np.int64), 73)
    p = np.tile(np.array([-0., np.nextafter(0., 1.), .97, np.nextafter(1., 0.)]), 73)
    expected = np.mean([-math.log(v) if a else -math.log1p(-v) for a, v in zip(y, p)])
    metrics = _probability_metrics(y.view(NoList), p.view(NoList), "probability")
    assert metrics["log_loss"].hex() == float(expected).hex()


@pytest.mark.parametrize("method", ["equal_width", "quantile"])
def test_n81_dispatch_preserves_order_and_calibration_reduction(method, monkeypatch):
    from workbench.engine.packs.roc_diagnostics import calibration

    scores = np.tile(np.array([.55, .79, 0., .50, np.nextafter(.5, 1.), .02, .51, 1.]), 23)
    y = (np.arange(len(scores)) % 3 == 0).astype(np.int64)
    options = dict(calibration_method=method, n_bins=10)
    edges, codes = calibration._calibration_edges(scores, **options)
    bins = calibration._calibration_bins(y, scores, **options)
    assert len(bins) == len(edges) - 1
    for index, entry in enumerate(bins):
        selected = codes == index
        assert entry["count"] == selected.sum() and entry["positive_count"] == y[selected].sum()
        if entry["count"]:
            assert entry["mean_predicted_probability"].hex() == float(scores[selected].mean()).hex()
            assert entry["observed_positive_rate"].hex() == float(y[selected].mean()).hex()
        else:
            assert entry["mean_predicted_probability"] is entry["observed_positive_rate"] is None
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert json.dumps(calibration._calibration_bins(y, scores, **options)) == json.dumps(bins)


def test_n81_keep_empty_bins_when_declared_groups_outnumber_rows():
    from workbench.data_v2 import group_slices

    positions, offsets = group_slices(np.array([3, 1, 3]), 6)
    assert tuple(positions) == (1, 0, 2) and tuple(offsets) == (0, 0, 1, 1, 3, 3, 3)
    with pytest.raises(RuntimeError, match="group code"):
        group_slices(np.array([-1, 1, 1]), 2)


@pytest.mark.parametrize("operation,options", [
    ("roc.curve", {"threshold_policy": "unique_scores"}),
    ("roc.calibration", {"calibration_method": "equal_width", "n_bins": 4}),
])
def test_registered_binary_diagnostics_keep_arrays_and_match_scalar_receipts(operation, options, monkeypatch):
    from workbench.agent.p7_pack_registry import p7_pack_registry
    from workbench.engine.packs.roc_diagnostics import common

    frame = pd.DataFrame({"case": [7, 3, 7, 3, 3], "risk": [.4, .2, .6, .4, .125]})
    request = {
        "operation_id": operation, "input_mode": "frame",
        "column_bindings": {"truth": "case", "scores": "risk"},
        "options": {"positive_label": 7, "score_semantics": "probability", **options},
    }
    adapter = p7_pack_registry.get(operation)
    adapter.validate(request)
    with monkeypatch.context() as patch:
        patch.setattr(common, "_numeric_binary_pair", lambda *_: None)
        expected = adapter.execute(frame, request)
    monkeypatch.setattr(common, "_as_1d_list", lambda *_: pytest.fail("Keep complete numeric inputs in arrays"))
    result = adapter.execute(frame, request)
    adapter.validate_result(result)
    assert json.dumps(result) == json.dumps(expected)


def test_binary_diagnostic_columns_preserve_labels_and_rejection_priority():
    from workbench.engine.packs.roc_diagnostics import common

    def prepare(labels, scores, positive):
        return common._validate_inputs(labels, scores, positive_label=positive,
                                       score_semantics="probability", missing_policy="reject")

    scores = np.array([.2, .7, .6, .8])
    for labels, value in ((np.array([-0., 2., 0., 2.]), 2), (np.array([False, True] * 2), True),
                          (np.array([2**63, 2**63 + 1] * 2, dtype=np.uint64), 2**63 + 1)):
        current = prepare(labels, scores, value)
        reference = prepare(list(labels), list(scores), value)
        assert np.shares_memory(current.scores, scores)
        assert current.y_binary.tobytes() == reference.y_binary.tobytes()
        assert json.dumps(current.negative_label) == json.dumps(reference.negative_label)
    for value, reason in [(8, "EMPTY_CLASS"), (4, "NON_BINARY_TARGET")]:
        with pytest.raises(common.RocDiagnosticsPackError) as rejected:
            prepare(np.arange(1, 5), scores, value)
        assert rejected.value.reason_code == "ROC_DIAGNOSTICS_" + reason
