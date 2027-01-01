"""Each DirectLiNGAM resample reports a determined, undetermined or degenerate order of its own."""
import json

import numpy as np
import pandas as pd
import pytest

from workbench import statistical_test_causal_direction as subject
from workbench.native_causal_graph import (ORDER_DEGENERATE, ORDER_DETERMINED, ORDER_UNDETERMINED,
                                           direct_lingam_order, direct_lingam_order_resamples)

ROWS = 90
RNG = np.random.default_rng(602)
CAUSE = RNG.exponential(size=ROWS)
CHAIN = np.column_stack([CAUSE, CAUSE + RNG.exponential(size=ROWS), RNG.exponential(size=ROWS)])
CHAIN[:, 2] += CHAIN[:, 1]
MIRRORED = np.column_stack([CAUSE[:45], CAUSE[45:]])
SYMMETRIC = np.vstack([MIRRORED, MIRRORED[:, ::-1]])


def draws(count, size=ROWS, rows=ROWS):
    return RNG.integers(0, rows, (count, size))


def single(sample):
    try:
        return direct_lingam_order(sample), ORDER_DETERMINED
    except ValueError as error:
        return None, ORDER_UNDETERMINED if "no unique causal order" in str(error) else ORDER_DEGENERATE


@pytest.mark.parametrize("data", [CHAIN, CHAIN[:, :2], SYMMETRIC], ids=["three", "two", "symmetric"])
def test_every_draw_matches_the_single_sample_order(data):
    indices = draws(24)
    orders, statuses = direct_lingam_order_resamples(data, indices)
    for picked, order, status in zip(indices, orders, statuses, strict=True):
        expected, expected_status = single(data[picked])
        assert status == expected_status
        if expected is not None:
            assert order.tolist() == expected


def test_the_three_outcomes_are_separate_and_cover_every_draw():
    constant = np.zeros(ROWS, dtype=int)
    symmetric = np.arange(ROWS)
    indices = np.vstack([symmetric, constant, draws(6)])
    orders, statuses = direct_lingam_order_resamples(SYMMETRIC, indices)
    assert statuses[0] == ORDER_UNDETERMINED
    assert statuses[1] == ORDER_DEGENERATE
    counts = [int(np.sum(statuses == status)) for status in (ORDER_DETERMINED, ORDER_UNDETERMINED, ORDER_DEGENERATE)]
    assert sum(counts) == len(indices)
    assert not orders[statuses != ORDER_DETERMINED].any()


def test_threads_never_change_a_result():
    indices = draws(17)
    reference = direct_lingam_order_resamples(CHAIN, indices, threads=1)
    for threads in (2, 4, 64):
        repeated = direct_lingam_order_resamples(CHAIN, indices, threads=threads)
        assert all(left.tobytes() == right.tobytes() for left, right in zip(reference, repeated, strict=True))


def test_row_order_inside_a_draw_and_units_do_not_change_the_order():
    indices = draws(12)
    orders, statuses = direct_lingam_order_resamples(CHAIN, indices)
    for data, picked in ((CHAIN, indices[:, ::-1]), (CHAIN * [2.0 ** 30, 2.0 ** -30, 1.0], indices)):
        repeated, repeated_statuses = direct_lingam_order_resamples(data, picked)
        np.testing.assert_array_equal(repeated_statuses, statuses)
        np.testing.assert_array_equal(repeated, orders)


def test_column_order_relabels_the_result():
    indices, permutation = draws(12), np.array([2, 0, 1])
    orders, statuses = direct_lingam_order_resamples(CHAIN, indices)
    permuted, permuted_statuses = direct_lingam_order_resamples(CHAIN[:, permutation], indices)
    np.testing.assert_array_equal(permuted_statuses, statuses)
    determined = statuses == ORDER_DETERMINED
    np.testing.assert_array_equal(permutation[permuted[determined]], orders[determined])


def test_resamples_may_be_smaller_or_larger_than_the_data_and_leave_it_alone():
    before = CHAIN.tobytes()
    for size in (30, 200):
        orders, statuses = direct_lingam_order_resamples(CHAIN, draws(5, size))
        assert orders.shape == (5, 3) and statuses.shape == (5,)
    assert CHAIN.tobytes() == before


@pytest.mark.parametrize("indices", [
    np.zeros((0, 40), dtype=int), np.zeros((2, 29), dtype=int), np.zeros(40, dtype=int), np.zeros((2, 40)),
    np.full((2, 40), ROWS), np.full((2, 40), -1)])
def test_invalid_resample_indices_are_refused(indices):
    with pytest.raises(ValueError, match="indices must hold"):
        direct_lingam_order_resamples(CHAIN, indices)


@pytest.mark.parametrize("value", [np.nan, np.inf])
def test_a_nonfinite_value_only_spoils_the_draws_that_use_it(value):
    data = CHAIN.copy()
    data[0, 0] = value
    indices = np.vstack([np.arange(ROWS), RNG.integers(1, ROWS, ROWS)])
    _, statuses = direct_lingam_order_resamples(data, indices)
    assert statuses[0] == ORDER_DEGENERATE
    assert statuses[1] == single(CHAIN[indices[1]])[1]


def directions(data, columns="abc", **settings):
    frame = pd.DataFrame(data, columns=list(columns[:data.shape[1]]))
    version = settings.pop("method_version", None)
    options = {"bootstrap_replications": 60, **settings}
    chosen = {} if version is None else {"method_version": version}
    return subject.causal_directions(frame, list(frame.columns), options, **chosen)


def relabel_draws(monkeypatch, replacement):
    """Give the resamples the listed statuses in turn; the full sample keeps its own."""
    original, seen = subject.direct_lingam_order_resamples, []

    def altered(data, indices, **settings):
        orders, statuses = original(data, indices, **settings)
        if len(indices) == 1 and np.array_equal(indices[0], np.arange(len(data))):
            return orders, statuses
        for position in range(len(statuses)):
            statuses[position] = replacement[len(seen) % len(replacement)] or statuses[position]
            seen.append(position)
        return orders, statuses

    monkeypatch.setattr(subject, "direct_lingam_order_resamples", altered)


def test_version_one_is_the_default_and_adds_no_field():
    omitted, explicit = directions(CHAIN), directions(CHAIN, method_version=1)
    assert repr(omitted) == repr(explicit)
    for row in omitted:
        assert "method_version" not in row
        assert "order undetermined" not in row["effect"]["bootstrap_share"]
        assert set(row["effect"]["bootstrap"]) == {"replications", "seed", "resample_rows", "method"}


@pytest.mark.parametrize("version", [0, 3, True, "2", 2.0, None])
def test_unknown_method_versions_are_refused(version):
    frame = pd.DataFrame(CHAIN, columns=list("abc"))
    with pytest.raises(ValueError, match="method version"):
        subject.causal_directions(frame, list("abc"), {}, method_version=version)


def test_version_two_keeps_the_estimate_when_every_order_is_determined():
    for old, new in zip(directions(CHAIN), directions(CHAIN, method_version=2), strict=True):
        assert new["method_version"] == 2
        assert new["effect"]["bootstrap_share"].pop("order undetermined") == 0
        assert new["effect"]["causal_relation_share"].pop("order undetermined") == 0
        for name in ("statistic", "p_value", "variables", "nobs"):
            assert new[name] == old[name]
        for name in ("direct_edge", "causal_order", "total_effect", "coefficient", "causal_relation", "conditioned_on",
                     "direction_determined"):
            assert new["effect"][name] == old["effect"][name]
        assert new["effect"]["conclusion"].replace(", order undetermined 0%", "") == old["effect"]["conclusion"]
        for name in ("bootstrap_share", "causal_relation_share"):
            assert new["effect"][name] == pytest.approx(old["effect"][name], abs=1e-15)


def test_an_undetermined_sample_reports_no_direction_in_any_row_order():
    for data in (SYMMETRIC, SYMMETRIC[::-1]):
        row, = directions(data, method_version=2)
        effect = row["effect"]
        assert row["statistic"] is None and row["p_value"] is None
        for name in ("direct_edge", "coefficient", "p_value_holm", "total_effect", "candidate", "causal_order",
                     "conditioned_on"):
            assert effect[name] is None, name
        for name in ("direction_determined", "most_supported_edge_determined", "causal_relation_determined"):
            assert effect[name] is False, name
        assert effect["causal_relation_estimate"] == "order undetermined"
        assert effect["conclusion"].startswith("the causal order is not determined: ")
        assert "; most supported direct edge" in effect["conclusion"]
        assert "; causal relation: " in effect["conclusion"]
        assert "no direct effect" not in effect["conclusion"]
        json.dumps(row, allow_nan=False)


def test_undetermined_draws_stay_in_the_denominator_and_support_nothing(monkeypatch):
    relabel_draws(monkeypatch, [ORDER_UNDETERMINED, None, None])
    for row in directions(CHAIN, method_version=2):
        effect = row["effect"]
        assert effect["bootstrap"]["replications"] == 60
        assert (effect["bootstrap"]["determined"], effect["bootstrap"]["undetermined"]) == (40, 20)
        for name in ("bootstrap_share", "causal_relation_share"):
            shares = effect[name]
            assert shares["order undetermined"] == pytest.approx(1 / 3)
            assert sum(shares.values()) == pytest.approx(1)
        assert effect["direction_determined"] is False
    linked = directions(CHAIN, method_version=2, focus=["a", "b"])[0]["effect"]
    assert linked["direct_edge"] == "a -> b"
    assert linked["bootstrap_share"]["no direct edge"] < 0.1


def test_degenerate_draws_leave_the_shares_and_are_counted(monkeypatch):
    relabel_draws(monkeypatch, [ORDER_DEGENERATE] + [None] * 14 + [ORDER_UNDETERMINED] + [None] * 14)
    bootstrap = directions(CHAIN, method_version=2)[0]["effect"]["bootstrap"]
    assert (bootstrap["requested"], bootstrap["replications"]) == (60, 58)
    assert (bootstrap["determined"], bootstrap["undetermined"], bootstrap["degenerate"]) == (56, 2, 2)


def test_a_large_undetermined_share_never_counts_as_determined(monkeypatch):
    relabel_draws(monkeypatch, [ORDER_UNDETERMINED])
    effect = directions(CHAIN, method_version=2)[0]["effect"]
    assert effect["most_supported_edge"] == effect["causal_relation"] == "order undetermined"
    assert effect["bootstrap_share"]["order undetermined"] == 1
    assert not effect["most_supported_edge_determined"] and not effect["causal_relation_determined"]
    assert "order undetermined in 100% of resamples, determined" not in effect["conclusion"]


def test_too_many_degenerate_draws_are_refused(monkeypatch):
    relabel_draws(monkeypatch, [ORDER_DEGENERATE, None])
    with pytest.raises(ValueError, match="cannot bootstrap the graph: 30 of 60"):
        directions(CHAIN, method_version=2)


def test_three_way_collinearity_is_refused_by_name():
    dependent = np.column_stack([CHAIN[:, 0], CHAIN[:, 1], CHAIN[:, 0] + CHAIN[:, 1]])
    with pytest.raises(ValueError, match="linear combination"):
        directions(dependent, method_version=2)


def test_version_two_draws_the_same_rows_as_version_one(monkeypatch):
    picked = []
    original = subject.direct_lingam_order_resamples
    monkeypatch.setattr(subject, "direct_lingam_order_resamples",
                        lambda data, indices, **settings: picked.append(indices) or original(data, indices, **settings))
    directions(CHAIN, method_version=2, seed=11, bootstrap_replications=50)
    generator = np.random.default_rng(11)
    np.testing.assert_array_equal(np.vstack(picked[1:]), [generator.integers(0, ROWS, ROWS) for _ in range(50)])


def test_strong_resample_support_never_settles_an_undetermined_sample(monkeypatch):
    original = subject.direct_lingam_order_resamples

    def undetermined_sample(data, indices, **settings):
        orders, statuses = original(data, indices, **settings)
        if len(indices) == 1:
            statuses[:] = ORDER_UNDETERMINED
        return orders, statuses

    monkeypatch.setattr(subject, "direct_lingam_order_resamples", undetermined_sample)
    effect = directions(CHAIN, method_version=2, focus=["a", "b"])[0]["effect"]
    assert effect["bootstrap_share"]["a -> b"] >= effect["confidence_level"]
    for name in ("direction_determined", "most_supported_edge_determined", "causal_relation_determined"):
        assert effect[name] is False, name
    assert "of resamples, determined" not in effect["conclusion"]
    assert effect["conclusion"].startswith("the causal order is not determined: ")
