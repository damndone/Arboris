"""Preregistered simulation, external variance oracles and evidence retention."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest


PLAN = Path(__file__).resolve().parents[1] / "scripts/inference_sim/design.json"


def simulator():
    assert importlib.util.find_spec("inference_sim.study") is not None, (
        "the preregistered simulation entry point has not been implemented"
    )
    from inference_sim import study
    return study


def test_small_blocks_execute_every_preregistered_method_reproducibly():
    study = simulator()
    plan = json.loads(PLAN.read_text())
    for cell in plan["cells"]:
        left = study.simulate_block(cell, 0, size=4, pilot=True)
        right = study.simulate_block(cell, 0, size=4, pilot=True)
        assert set(left) == set(cell["methods"])
        for key, data in left.items():
            assert data.shape == (4, len(study.FIELDS))
            assert np.array_equal(data, right[key], equal_nan=True)
            assert np.isin(data[:, -1], [0, 1, 2, 3, 4]).all()
            assert (data[:, -1] == 0).any(), (cell["id"], key)
    first = plan["cells"][0]
    for next_block, pilot in [(1, True), (0, False)]:
        assert not np.array_equal(study.simulate_block(first, 0, size=4, pilot=True)["HC3"],
                                  study.simulate_block(first, next_block, size=4, pilot=pilot)["HC3"])


@pytest.mark.parametrize("kind, expected", [
    ("ols", [1.38571428571428545, .36129908142571737, .44249919701463947, .53933480545202395, .83038675900393599]),
    ("aw", [1.43859649122806998, .27807096879515242, .34056599291475359, .35216247953144214, .45614405247650219]),
    ("fw", [1.43859649122806976, .25973457108630843, .29039207852786847, .32507561889931186, .41945132454709755]),
])
def test_weighted_slope_and_hc_match_r_sandwich_3_1_1(kind, expected):
    simulator()
    from inference_sim.linear import linear_fit
    x = np.array([-2., -1., 0., 1., 2., 4.])
    y = np.array([[3., 2., 5., -1., 8., 11.]])
    w = np.ones(6) if kind == "ols" else np.array([1., 2., 3., 1., 2., 1.])
    estimate, se, _, _ = linear_fit(x, y, w, kind)
    actual = [estimate[0], *(se[name][0] for name in ("HC0", "HC1", "HC2", "HC3"))]
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-14)


def test_cr2_contrast_df_and_cr3_match_clubsandwich_0_7_0():
    simulator()
    from inference_sim.linear import cluster_fit
    m = np.array([3., 6., 4., 8., 3., 5.])
    y = np.array([[-1., .5, 1.2, -.5, 3., 1.]])
    estimate, se, nu = cluster_fit(y, m)
    actual = [estimate[0], se["CR1S"][0], se["CR2_Satt"][0], nu, se["CR3"][0]]
    np.testing.assert_allclose(actual, [.2557692307692309, .9315104894904048,
                               1.0619768455875354, 3.5475900908304014, 1.3830019839484333],
                               rtol=1e-12, atol=1e-14)


def test_undefined_replicates_and_unbounded_intervals_are_counted():
    study = simulator()
    from inference_sim.runner import summarize
    result = study.record([0, 1, 2, 3], [1, 1, 1, 1], [1, 3, 9, np.nan],
                          [1, 5, 7, 1], [2, 2, np.inf, 2])
    summary = summarize(result)
    assert summary["attempted"] == 4
    assert summary["refused"] == 1
    assert summary["coverage"]["rate"] == pytest.approx(2/3)
    assert summary["size"]["rate"] == pytest.approx(1/3)
    assert summary["power"]["rate"] == pytest.approx(1/3)
    assert summary["delivered_coverage"]["rate"] == pytest.approx(.5)
    assert summary["coverage"]["mcse"] == pytest.approx(np.sqrt((2/3)*(1/3)/3))


def test_cox_score_residuals_match_r_survival_3_8_6():
    simulator()
    from inference_sim.likelihood import cox_fit
    failures = np.array([[.2, 1.2, .81, .64, 1.12, .39, .08, .96, .72, .52, 1.23, .42]])
    out = cox_fit(np.minimum(failures, 1), failures<=1, np.repeat([0,1],6),
                  np.repeat(np.arange(6),2))
    result = [out["model"][0,0], *(out[key][0,1] for key in ("model","HC0","CR1S"))]
    # survival::coxph(Surv(time, event)~a,ties="breslow") and residuals(type="score").
    np.testing.assert_allclose(result,[.297179495022942,.673426323053292,
                                      .617775165057365,.300659340354589],rtol=1e-12)


def test_ordinal_fit_and_joint_observed_information_against_50_digit_likelihood():
    simulator()
    import mpmath as mp
    from inference_sim.likelihood import _ordinal
    counts = np.array([[2,3,1],[3,1,2],[1,3,2],[3,2,1],[1,2,3],[2,2,2]])
    fitted = _ordinal(counts[None,:,:],6,6)
    with mp.workdps(50):
        def loglik(lo,hi,beta,groups=range(6)):
            total = mp.mpf(0)
            for g in groups:
                x = int(g>=3)
                p0 = mp.sigmoid(lo-x*beta)
                p2 = mp.sigmoid(x*beta-hi)
                total += sum(int(count)*mp.log(p) for count,p in zip(counts[g],(p0,1-p0-p2,p2)))
            return total
        beta = mp.findroot(lambda a,b,c:tuple(mp.diff(loglik,(a,b,c),powers)
                           for powers in ((1,0,0),(0,1,0),(0,0,1))),(-1,1,0))
        orders = [(1,0,0),(0,1,0),(0,0,1)]
        info = mp.matrix(3)
        for j in range(3):
            for k in range(3):
                both = tuple(a+b for a,b in zip(orders[j],orders[k]))
                info[j,k] = -mp.diff(loglik,tuple(beta),both)
        bread = info**-1
        ref = [float(beta[2]),float(mp.sqrt(bread[2,2]))]
    np.testing.assert_allclose(fitted["model"][0,:2],ref,rtol=1e-12,atol=1e-14)


def test_retained_block_checksum_detects_changed_bytes(tmp_path):
    simulator()
    from inference_sim import runner
    plan = json.loads(PLAN.read_text())
    cell = plan["cells"][0]
    result = runner.run_cell(tmp_path,cell,"pilot",plan)
    folder = tmp_path/cell["id"]
    assert runner.verify_cell(folder,cell,1,100)==result
    block = next(folder.glob("*.npz"))
    with block.open("ab") as out:
        out.write(b"corrupt-checksum-test")
    with pytest.raises(RuntimeError,match="Unverifiable block"):
        runner.verify_cell(folder,cell,1,100)
