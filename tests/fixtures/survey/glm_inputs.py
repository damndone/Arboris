"""Generate the fixed synthetic responses and export identical replicate weights to R and Stata."""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from workbench.survey import SurveyDesign
from workbench.survey.replicates import build_replicates


def inputs():
    frame = pd.read_csv(Path(__file__).with_name("design.csv"))
    rng = np.random.default_rng(20261229)
    x = frame.x1 - frame.x1.mean()
    z = frame.x2 - frame.x2.mean()
    frame["chosen"] = rng.binomial(1, 1 / (1 + np.exp(-0.1 - 0.32 * x + 0.11 * z)))
    frame["visits"] = rng.poisson(np.exp(0.45 - 0.16 * x + 0.055 * z))
    frame["duration"] = rng.integers(1, 8, size=len(frame))
    frame["fpc"] = 7 + pd.factorize(frame.stratum)[0]
    for i in range(1, 12):
        frame[f"rw{i}"] = frame.weight * rng.uniform(0.3, 1.7, size=len(frame))
    return frame


def verify_refits(directory):
    """Compare Stata's standard and double-precision saved draws with both svy outputs."""
    sizes = {"jackknife": 16, "brr": 16, "provided": 11, "bootstrap": 2000}
    for method, size in sizes.items():
        for model in ("logit", "probit", "poisson"):
            table = pd.read_stata(directory / f"{method}-{model}.dta")
            b = table.iloc[:, [-1, -3, -2]].to_numpy(dtype=float)
            assert b.shape == (size, 3)
            for precision, name in ((np.float32, "stata"), (np.float64, "stata-refits")):
                rows = Path(__file__).with_name(f"glm-{name}.txt").read_text().splitlines()
                expected = np.array([row.split()[5] for row in rows if row.startswith(f"{method} {model} ")], float)
                scale = .5 if method == "jackknife" else 1 / size
                estimates = b.astype(precision).astype(float)
                se = np.sqrt(scale * ((estimates - estimates.mean(axis=0))**2).sum(axis=0))
                np.testing.assert_allclose(se, expected, rtol=1e-12, atol=0)
                print(method, model, precision.__name__, max(abs(se-expected)))


if __name__ == "__main__" and len(sys.argv) == 2:
    verify_refits(Path(sys.argv[1]))
elif __name__ == "__main__":
    data = inputs()
    design = SurveyDesign(frame=data, weight="weight", strata="stratum", psu="psu")
    columns = [data]
    for method, prefix in (("jackknife", "jk"), ("brr", "br"), ("bootstrap", "bs")):
        weights, _ = build_replicates(design, method)
        columns.append(pd.DataFrame(weights, columns=[prefix + str(i + 1) for i in range(weights.shape[1])]))
    data.to_csv("glm.csv", index=False)
    pd.concat(columns, axis=1).to_csv("replicates.csv", index=False)
