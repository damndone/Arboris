import numpy as np
import pandas as pd

from workbench import native_kernels
from workbench.engine.packs.multivariate import cronbach_alpha


def test_n113_omitted_columns_keep_sequential_totals_and_numpy_variances(monkeypatch):
    data = np.asfortranarray(np.random.default_rng(21).normal(size=(271, 13)))
    data[:, 1] *= 1e20
    data[:, 4] = -data[:, 1]
    omitted = native_kernels.omission_variances(data)
    if omitted is not None:
        expected = np.array([np.var(np.delete(data, i, axis=1).sum(axis=1), ddof=1) for i in range(13)])
        assert omitted.tobytes() == expected.tobytes()
    assert native_kernels.omission_variances(data.copy()) is None
    frame = pd.DataFrame(data, columns=[f"item{i}" for i in range(13)])
    result = cronbach_alpha(frame, list(frame))
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert result == cronbach_alpha(frame, list(frame))


def test_n114_result_arrays_preserve_shape_scalars_and_pack_rejections():
    import pytest

    from workbench.engine.packs import repeated_measures_anova
    from workbench.engine.packs.multivariate.common import json_native as multivariate
    from workbench.engine.packs.time_series.common import json_native as time_series

    matrix = np.asfortranarray([[-0., 2.], [1e-308, 1e20]])
    for convert, reason in ((multivariate, "MULTIVARIATE_NON_FINITE_VALUE"),
                            (time_series, "TIME_SERIES_NON_FINITE_RESULT"),
                            (repeated_measures_anova._json_native, "REPEATED_MEASURES_ANOVA_NON_FINITE_RESULT")):
        result = convert({"matrix": matrix, "labels": np.array([2**63 + 7], dtype=np.uint64)})
        assert np.array(result["matrix"]).tobytes() == matrix.tobytes()
        assert result["labels"] == [2**63 + 7]
        assert convert(np.empty((2, 0))) == [[], []]
        with pytest.raises(ValueError, match=reason):
            convert(np.array([0., np.inf]))
    assert time_series(np.array([2. + 1e-12j])) == [2.]
    with pytest.raises(ValueError, match="materially complex"):
        time_series(np.array([2. + 1e-6j]))
