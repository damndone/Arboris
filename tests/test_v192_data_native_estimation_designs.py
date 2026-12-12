import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps
from workbench.estimation_v2.linear import _prepare_frame


@pytest.mark.parametrize("extension", [False, True])
def test_n58_match_original_linear_buffers(extension, monkeypatch):
    data = pd.DataFrame({
        "y": [-0., np.nan, 3., 8., 15., np.inf, 22.],
        "x": [2**60 + 13, 3, 4, 8, 9, 2**53 + 1, 17],
        "z": [1., 5., 7., 9., 21., 27., 12.],
        "w": [1., -0., np.nan, 0., .02, 3., 5.],
    }, index=[1] * 7)
    if extension:
        data["x"] = data["x"].astype("Int64")
    values = data[["y", "z", "x", "w"]].to_numpy(dtype=float, na_value=np.nan)
    keep = np.flatnonzero(~np.isnan(values).any(axis=1) & (values[:, -1] > 0))
    design = np.column_stack([np.ones(len(keep)), values[keep, 1:3]]).T
    if not extension and bitmaps.library() is not None:
        def forbid_dense(*args, **kwargs):
            pytest.fail("Use the shared native complete-case mask before packing the design")
        monkeypatch.setattr(pd.DataFrame, "to_numpy", forbid_dense)
    names, positions, y, x, w = _prepare_frame(data, "y", ["z", "x"], "w")
    assert names == ("Intercept", "z", "x")
    for actual, expected in [(positions, keep), (y, values[keep, 0]), (x, design), (w, values[keep, -1])]:
        assert actual.flags.c_contiguous and actual.tobytes() == expected.tobytes()


def test_n58_reject_weight_even_on_incomplete_row_and_preserve_intercept_only():
    frame = pd.DataFrame({"y": [np.nan, 3., 1.], "w": [-1., 1., 2.]})
    with pytest.raises(ValueError, match="finite and nonnegative"):
        _prepare_frame(frame, "y", [], "w")
    _, rows, y, design, w = _prepare_frame(frame, "y", [])
    assert w is None and np.array_equal(rows, [1, 2])
    assert np.array_equal(y, [3., 1.]) and np.array_equal(design, [[1., 1.]])
    with pytest.raises(ValueError, match="insufficient complete"):
        _prepare_frame(frame.iloc[:1], "y", [])


def test_n59_stage_design_views_and_array_solver_share_exact_sample():
    from workbench.estimation_v2.iv import first_stages_frame, fit_2sls_arrays, fit_2sls_frame

    z1, z2, x, noise = np.random.default_rng(472).normal(size=(4, 45))
    frame = pd.DataFrame({"y": z1 + noise, "d": z1 + z2 - noise, "x": x, "z1": z1, "z2": z2})
    frame.loc[3, "d"] = frame.loc[17, "z2"] = np.nan
    roles = dict(y="y", exog=["x"], endog=["d"], instruments=["z2", "z1"])
    stage = first_stages_frame(frame, **roles)
    views = (stage.outcome, stage.included, stage.instruments, stage.endogenous)
    assert all(view.base is stage.outcome.base for view in views), "Pack IV roles into one ordered buffer"
    retained = frame.dropna()
    assert np.array_equal(stage.row_positions, retained.index)
    expected = retained.assign(const=1.)[["y", "const", "x", "z2", "z1", "d"]].to_numpy()
    assert np.column_stack(views).tobytes() == expected.tobytes()
    point = fit_2sls_arrays(expected[:, 0], expected[:, 1:3], expected[:, 5:], expected[:, 3:5])
    joint = fit_2sls_frame(frame, **roles, first_stage=True)
    assert point.coefficients.tobytes() == joint.coefficients.tobytes()
    assert joint.first_stages[0].covariance.tobytes() == stage.first_stages[0].covariance.tobytes()


def test_n59_preserve_refusals_before_native_iv():
    from workbench.estimation_v2.iv import first_stages_frame, fit_2sls_frame

    roles = dict(y="y", exog=[], endog=["d"], instruments=["z"])
    frame = pd.DataFrame({"y": [np.nan], "z": [2.], "d": [0.]})
    with pytest.raises(ValueError, match="nonempty sample"):
        fit_2sls_frame(frame, **roles)
    with pytest.raises(ValueError, match="nonfinite IV outcome"):
        first_stages_frame(frame.assign(y=np.inf), **roles)
    ambiguous = pd.DataFrame([[1., 2., 3., 4.]], columns=pd.MultiIndex.from_tuples(
        [("y", 1), ("z", 1), ("z", 2), ("d", 1)]))
    with pytest.raises(ValueError, match="unique coefficient and source"):
        first_stages_frame(ambiguous, **roles)
