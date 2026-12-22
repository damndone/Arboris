"""Core IV estimates against the checked-in R/fixest reference on all three designs."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


FIXTURE = Path(__file__).parent / "fixtures" / "fast_engine_iv"


@pytest.mark.parametrize("case", ["just", "over", "two_endogenous"])
def test_two_stage_coefficients_against_fixest(case):
    from workbench.estimation_v2.iv import fit_2sls_arrays

    frame = pd.read_csv(FIXTURE / "data.csv")
    ref = json.loads((FIXTURE / "oracle.json").read_text())["cases"][case]
    endogenous = [ref["endog"]] if isinstance(ref["endog"], str) else ref["endog"]
    instruments = [ref["instruments"]] if isinstance(ref["instruments"], str) else ref["instruments"]
    exog = np.column_stack((np.ones(len(frame)), frame["w"]))
    result = fit_2sls_arrays(frame["y"].to_numpy(), exog, frame[endogenous].to_numpy(),
                             frame[instruments].to_numpy())
    names = ["Intercept", "w", *endogenous]
    expected = [ref["robust"]["coefficients"][name] for name in names]
    np.testing.assert_allclose(result.coefficients, expected, rtol=1e-10, atol=0)


def test_two_endogenous_against_recorded_stata():
    from workbench.estimation_v2.iv import fit_2sls_arrays

    base = Path(__file__).parent
    data = base / "fixtures/postestimation/iv_two_endogenous_v1811/data.csv"
    frame = pd.read_csv(data, float_precision="round_trip")
    archive = base / "eval_v1811/iv_two_endogenous_independent_evidence/stata.tsv"
    values = dict(line.split("\t", 1) for line in archive.read_text().splitlines())
    fit = fit_2sls_arrays(frame.y, np.column_stack((np.ones(len(frame)), frame.x1)),
                          frame[["xe1", "xe2"]], frame[["z1", "z2"]])
    truth = [float(values[f"b_{term}"]) for term in ("Intercept", "x1", "xe1", "xe2")]
    np.testing.assert_allclose(fit.coefficients, truth, rtol=1e-10, atol=0)


def test_instrument_orthogonal_to_endogenous_is_not_identification():
    from workbench.estimation_v2.iv import fit_2sls_arrays

    d = np.array([-1., 1., -1., 1.])[:, None]
    z = np.array([-1., -1., 1., 1.])[:, None]
    with pytest.raises(ValueError, match="rank deficient"):
        fit_2sls_arrays(np.arange(4.), np.ones((4, 1)), d, z)


@pytest.mark.parametrize("bad_outcome", [np.array([1j, 2j, 3j]), np.array(["1", "2", "3"])])
def test_arrays_require_real_numeric_storage(bad_outcome):
    from workbench.estimation_v2.iv import fit_2sls_arrays

    with pytest.raises(ValueError, match="real numeric"):
        fit_2sls_arrays(bad_outcome, np.ones((3, 1)), np.eye(3)[:, :1], np.eye(3)[:, :1])


def test_named_iv_sample_and_hc0_moments_against_stata():
    from workbench.estimation_v2.iv import fit_2sls_frame

    data = Path(__file__).parent / "fixtures/postestimation/iv_two_endogenous_v1811/data.csv"
    frame = pd.read_csv(data, float_precision="round_trip")
    frame.insert(0, "unused", np.nan)
    excluded = frame.iloc[[0]].copy()
    excluded["xe1"] = np.nan
    frame = pd.concat([excluded, frame], ignore_index=True)
    fit = fit_2sls_frame(frame, y="y", exog=["x1"], endog=["xe1", "xe2"], instruments=["z1", "z2"])
    np.testing.assert_array_equal(fit.row_positions, np.arange(1, len(frame)))
    assert fit.names == ("Intercept", "x1", "xe1", "xe2")
    assert fit.scores.flags.c_contiguous
    covariance = fit.inverse_bread @ (fit.scores.T @ fit.scores) @ fit.inverse_bread.T
    archive = Path(__file__).parent / "eval_v1811/iv_two_endogenous_independent_evidence/stata.tsv"
    values = dict(line.split("\t", 1) for line in archive.read_text().splitlines())
    expected = [[float(values[f"cov_{a}_{b}"]) for b in fit.names] for a in fit.names]
    np.testing.assert_allclose(covariance, expected, rtol=1e-10, atol=0)

    native_covariance = fit.hc0_covariance()
    np.testing.assert_allclose(native_covariance, expected, rtol=1e-10, atol=0)
    r_moments = json.loads((archive.parent / "r_moment_reference.json").read_text())
    assert tuple(r_moments["terms"]) == fit.names
    np.testing.assert_allclose(native_covariance, r_moments["covariance"], rtol=1e-10, atol=0)


@pytest.mark.parametrize("case", ["just", "over", "two_endogenous"])
def test_iv_score_covariance_against_fixest(case):
    from workbench.estimation_v2.iv import fit_2sls_frame

    frame = pd.read_csv(FIXTURE / "data.csv", float_precision="round_trip")
    ref = json.loads((FIXTURE / "oracle.json").read_text())["cases"][case]
    endog = np.atleast_1d(ref["endog"]).tolist()
    excluded = np.atleast_1d(ref["instruments"]).tolist()
    fit = fit_2sls_frame(frame, y="y", exog=["w"], endog=endog, instruments=excluded)
    se = np.sqrt(np.diag(fit.inverse_bread @ (fit.scores.T @ fit.scores) @ fit.inverse_bread.T))
    truth = [ref["robust"]["std_error"][term] for term in fit.names]
    np.testing.assert_allclose(se, truth, rtol=1e-10, atol=0)
    native_se = np.sqrt(np.diag(fit.hc0_covariance()))
    np.testing.assert_allclose(native_se, truth, rtol=1e-10, atol=0)
