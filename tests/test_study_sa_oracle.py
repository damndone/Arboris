"""Independent all-row indicator regression and balanced-panel differences for the v2 oracle."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


FIX = Path(__file__).parent / "fixtures" / "sa_did"
PANELS = ("balanced", "unbalanced", "collinear", "mixed")


def panel(name):
    if name != "mixed":
        return pd.read_csv(FIX / f"panel_{name}.csv")
    rng = np.random.default_rng(5)
    rows = []
    for i in range(250):
        g = (1, 4, 5, 9, np.nan)[i % 5]
        a = rng.normal()
        for year in range(1, 8):
            e = year - g
            rows.append((i, year, g, a + .1 * year + (.8 + .5 * e if e >= 0 else 0) + rng.normal(0, .3)))
    return pd.DataFrame(rows, columns=["id", "year", "cohort", "y"])


def oracle(name):
    return json.loads((FIX / f"sunab_{name}_v2.json").read_bytes())


@pytest.mark.parametrize("name", PANELS)
def test_oracle_against_all_rows_indicators_and_known_effects(name):
    d = panel(name)
    lo, hi = d.year.min(), d.year.max()
    d = d.loc[~d.cohort.le(lo)]
    g = d.cohort.where(d.cohort.le(hi))
    e = d.year - g
    o = oracle(name)
    keys = list(zip(o["coef_g"], o["coef_e"], strict=True))
    assert len(d) == o["nobs"] and o["method_version"] == 2
    mask = g.notna() & e.ne(-1)
    assert sorted(keys) == sorted(set(zip(g[mask], e[mask])))
    cells = np.column_stack([g.eq(a) & e.eq(b) for a, b in keys])
    x = np.column_stack([cells, pd.get_dummies(d.id), pd.get_dummies(d.year, drop_first=True)]).astype(float)
    inv = np.linalg.pinv(x)
    b = inv @ d.y.to_numpy()
    scores = (inv[:len(keys)] * (d.y.to_numpy() - x @ b)).T
    cluster = pd.DataFrame(scores).groupby(d.id.to_numpy()).sum().to_numpy()
    np.testing.assert_allclose(b[:len(keys)], o["coef"], rtol=0, atol=1e-8)
    np.testing.assert_allclose(cluster.T @ cluster, o["vcov"], rtol=0, atol=1e-10)
    if d.groupby("id").size().nunique() == 1:
        means = d.assign(g=g.fillna(-1)).groupby(["g", "year"]).y.mean()
        closed = [(means[a, a+t] - means[a, a-1]) - (means[-1, a+t] - means[-1, a-1]) for a, t in keys]
        np.testing.assert_allclose(closed, o["coef"], rtol=0, atol=1e-10)
    post = e.ge(0)
    truth = (.8 + .5 * e[post]).mean()
    weights = cells[post].sum(axis=0) / post.sum()
    assert o["att_overall"] == pytest.approx(weights @ o["coef"], abs=1e-10)
    assert o["att_se"] == pytest.approx(np.sqrt(weights @ o["vcov"] @ weights), abs=1e-10)
    assert abs(o["att_overall"] - truth) < 3 * o["att_se"]
    if name == "balanced":
        old = json.loads((FIX / "sunab_balanced.json").read_bytes())
        assert abs(old["att_overall"] - truth) > 1


if __name__ == "__main__":
    import sys
    panel("mixed").to_csv(sys.stdout, index=False)
