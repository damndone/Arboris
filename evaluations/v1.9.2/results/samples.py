"""Reproduce the synthetic samples used for the independent R and Stata checks."""
from pathlib import Path
import hashlib
import sys

import numpy as np
import pandas as pd


def samples():
    source = pd.read_csv("tests/fixtures/ordered_cut_points/ordered.csv", float_precision="round_trip")
    random = np.random.default_rng(152)
    mean = np.exp(.5 - .2 * source.x + .3 * source.z)
    source = source.assign(yes=(source.five >= 3).astype(int), exposure=.5 + source.x.abs(),
                           visits=random.poisson(mean * random.gamma(2, .5, len(source))))
    base = source[["yes", "visits", "x", "z", "exposure"]]
    yield "base", base
    yield "alias", base.assign(x=2 * base.z)
    yield "constant", base.assign(x=1.)
    yield "missing", base.assign(x=np.nan)
    yield "vacant", base.iloc[:0]
    yield "separate", base.assign(x=base.x.where(base.index % 2 == 1), z=base.z.where(base.index % 2 == 0))
    yield "control", base.assign(u=np.arange(len(base)) + 1, w=base.x + base.z)
    yield "continuous", base[["z"]].assign(amount=base.x, x=1, twice=2 * base.z)
    z = (base.z * 10).round().astype(int)
    exact = base.assign(z=z, x=2 * z)
    yield "exact", exact
    after = exact.copy()
    after.loc[0, "x"] += 10
    after.loc[0, ["visits", "yes"]] = np.nan
    yield "postdrop", after
    one = base.assign(sector=np.where(base.index == 0, "west", "east"))
    one.loc[0, "x"] = np.nan
    yield "onelevel", one
    yield "survey", pd.read_csv("tests/fixtures/survey/glm.csv", float_precision="round_trip")

    random = np.random.default_rng(92055)
    index = np.arange(1000)
    u = index // 200 - 2
    count = np.array([14, 42, 94, 146, 188])[u + 2]
    visits = random.poisson(np.exp(.65 + .25 * u) * random.gamma(2.5, .4, len(u)))
    units = pd.DataFrame(dict(yes=(index % 200 < count).astype(int), u=u, exposure=1 + index % 3,
                              visits=visits, rare=random.poisson(np.exp(-.4 - .25 * u)),
                              small=100 * u, smaller=10000 * u, tiny=100000 * u))
    yield "units", units
    units = units.assign(case_id=index + 1)
    yield "units_id", units
    flag = (u > 0).astype(int)
    yield "flags", units.assign(binary=flag, binary_twice=2 * flag)

    random = np.random.default_rng(122929)
    firm = np.repeat(np.arange(1, 13), 8)
    x = random.normal(size=len(firm))
    y = .15 * x + np.repeat(random.normal(size=12), 8) + random.normal(size=len(firm))
    yield "clusters", pd.DataFrame(dict(firm=firm, x=x, amount=y))
    firm = np.repeat(np.arange(1, 61), 8)
    period = np.tile(np.arange(1, 9), 60)
    cohort = np.repeat(np.repeat([3, 5, 7, 0], 15), 8)
    active = ((period >= cohort) & (cohort > 0)).astype(int)
    x = random.normal(size=len(firm))
    y = .4*x + .35*active + .15*period + np.repeat(random.normal(size=60), 8) + random.normal(size=len(firm))
    yield "event", pd.DataFrame(dict(firm=firm, period=period, first=cohort, x=x, amount=y))


if __name__ == "__main__":
    output = Path(sys.argv[1]) / "inputs"
    output.mkdir(parents=True)
    for name, frame in samples():
        path = output / f"{name}.csv"
        frame.to_csv(path, index=False, mode="x")
        print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name, sep="  ")
