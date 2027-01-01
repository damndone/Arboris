"""Recheck the reported optimum. Run with PYTHONPATH=backend:tests:. from the project root."""
from itertools import product

import numpy as np

from test_v192_ordinal_fit import _random_ordered, _score_in_cut_coordinates
from workbench.engine.packs.v186_model_families.runtime import _at_cut_points, _fit_ordered


def check(case, seed, link, optimizer):
    x, levels = _random_ordered(seed, link, case == "mixed")
    if case == "sparse":
        levels[levels > 1] = 1
        levels[seed] = 2
    elif case == "shift":
        x["score0"] += 100
    elif case == "tails":
        x.loc[[1, 2], "score0"] = [16, -14]
    elif case == "near":
        x["close"] = x.score0 + np.random.default_rng(seed + 10).normal(size=len(x)) * 0.003
    model, fit = _fit_ordered(levels, x, link, {"optimizer": optimizer})
    public = _at_cut_points(fit, x.shape[1])
    score = _score_in_cut_coordinates(x.to_numpy(), levels, link, public.params)
    maximum = np.max(np.abs(score * public.bse))
    key = (case, seed, link, optimizer)
    assert maximum < 1e-8, (key, maximum)
    assert np.linalg.eigvalsh(public.cov_params() / np.outer(public.bse, public.bse)).min() > 0, key
    assert np.allclose(model.predict(fit.params).sum(axis=1), 1, atol=1e-14, rtol=0), key
    return maximum


if __name__ == "__main__":
    for case in ("random", "mixed", "sparse", "shift", "tails", "near"):
        settings = product(range(1, 17), ("logit", "probit"), ("bfgs", "lbfgs"))
        scores = [check(case, *setting) for setting in settings]
        print(case, len(scores), max(scores))
