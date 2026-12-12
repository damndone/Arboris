import numpy as np

from workbench import native_kernels


def test_n119_scaled_grouped_sums_keep_source_order_for_repeated_and_empty_codes(monkeypatch):
    values = np.random.default_rng(53).normal(size=(141, 9))
    values[::2] *= 1.e19
    codes = np.arange(141, dtype=np.int64) % 5
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(native_kernels, "_library", lambda: None)
        for matrix in (values, np.asfortranarray(values)):
            for weights in (None, np.linspace(-1., 1., 141)):
                expected = np.zeros((6, 9))
                np.add.at(expected, codes, matrix if weights is None else matrix * weights[:, None])
                actual = native_kernels.grouped_sums(matrix, codes, 6, weights=weights)
                assert actual.tobytes() == expected.tobytes()


def test_n120_matrix_wide_stopping_rule_and_nonconvergence_are_preserved(monkeypatch):
    import pytest

    from workbench.engine import sa_attgt
    from workbench.engine.sa_spec import SASpecError

    values = np.random.default_rng(19).normal(size=(91, 6))
    values[:, 0] *= 1e-12
    units, periods = np.arange(91) // 6, np.arange(91) % 7
    args = units, periods, 16, 7
    before = values.copy()
    candidate = sa_attgt._absorb_two_way(values, *args)
    np.testing.assert_array_equal(values, before)
    with monkeypatch.context() as patch:
        patch.setattr(sa_attgt, "_ABSORB_MAX_ITER", 1)
        with pytest.raises(SASpecError, match="SA_ABSORB_NO_CONVERGE"):
            sa_attgt._absorb_two_way(values, *args)
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert candidate.tobytes() == sa_attgt._absorb_two_way(values, *args).tobytes()
