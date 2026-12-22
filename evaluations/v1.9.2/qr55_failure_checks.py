"""Recompute the reference answers behind the v1.9.1 QR55 sentinel's wrong answers from the public QRData files.

Offline and model-free. Run from a checkout whose ``local/external/QRData`` holds the benchmark:
``python3 evaluations/v1.9.2/qr55_failure_checks.py``. Each line names the convention that reproduces the
reference, or shows that the common estimators do not.
"""

from __future__ import annotations

import sys
from collections import deque
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.formula.api as smf
from sklearn.linear_model import LinearRegression, LogisticRegression

DATA = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("local/external/QRData/benchmark/data")


def log_wage_percent() -> float:
    frame = pd.read_csv(DATA / "wage.csv")
    frame["hourly"] = frame.wage / frame.hours
    covariates = [name for name in frame.columns if name not in ("wage", "hours", "hourly")]
    fit = smf.ols("np.log(hourly) ~ " + " + ".join(covariates), data=frame.dropna()).fit()
    return round(fit.params["educ"] * 100, 2)


def full_time_share_gap(chain: str | None, locations: tuple[str, ...] | None) -> float:
    frame = pd.read_csv(DATA / "minwage.csv")
    if chain:
        frame = frame[frame.chain == chain]
    if locations:
        frame = frame[frame.location.isin(locations)]
    frame = frame.assign(state=np.where(frame.location == "PA", "PA", "NJ"),
                         share=frame.fullAfter / (frame.fullAfter + frame.partAfter))
    means = frame.groupby("state").share.mean()
    return round(means["NJ"] - means["PA"], 3)


def closeness(family_prefix: str) -> dict[str, float]:
    matrix = pd.read_csv(DATA / "florentine.csv", index_col=0)
    names = list(matrix.index)
    source = next(name for name in names if str(name).lower().startswith(family_prefix))
    distance = {source: 0}
    queue = deque([source])
    while queue:
        node = queue.popleft()
        for other in matrix.columns[matrix.loc[node] == 1]:
            if other not in distance:
                distance[other] = distance[node] + 1
                queue.append(other)
    total = sum(distance.values())
    unreachable = len(names) - len(distance)
    return {"reachable_only": round(1 / total, 3), "unreachable_as_n": round(1 / (total + unreachable * len(names)), 3)}


def effect_estimates(name: str, treatment: str, covariates: list[str], target: str) -> dict[str, float]:
    frame = pd.read_csv(DATA / name)
    treated = frame[treatment].to_numpy() == 1
    outcome = frame["y"].to_numpy()
    design = frame[covariates].to_numpy()
    score = LogisticRegression(max_iter=5000, C=1e6).fit(design, treated).predict_proba(design)[:, 1]
    control = ~treated
    if target == "ATT":
        weights = score / (1 - score)
        ipw = outcome[treated].mean() - np.sum(weights[control] * outcome[control]) / np.sum(weights[control])
        rows = treated
    else:
        weights = (1 - score) / score
        ipw = np.sum(weights[treated] * outcome[treated]) / np.sum(weights[treated]) - outcome[control].mean()
        rows = control
    adjusted = (LinearRegression().fit(design[treated], outcome[treated]).predict(design[rows])
                - LinearRegression().fit(design[control], outcome[control]).predict(design[rows])).mean()
    coefficient = LinearRegression().fit(np.column_stack([treated, design]), outcome).coef_[0]
    return {"ipw": round(ipw, 3), "regression_adjustment": round(adjusted, 3), "ols_coefficient": round(coefficient, 3)}


if __name__ == "__main__":
    print("percent change per year of education, log outcome, all covariates:", log_wage_percent(), "(reference 4.11%)")
    print("full-time share gap after, NJ minus PA, mean of restaurant shares:",
          full_time_share_gap(None, None), "(reference 0.048)")
    print("same, Burger King in north/south NJ and PA:",
          full_time_share_gap("burgerking", ("northNJ", "southNJ", "PA")), "(reference 0.032)")
    print("GUADAGNI closeness:", closeness("guad"), "(reference 0.022)")
    jobs = [f"x{i}" for i in range(17)]
    for name, reference in (("jobs_1.csv", 0.025), ("jobs_7.csv", 0.075), ("jobs_9.csv", 0.073)):
        print(name, "ATT", effect_estimates(name, "t", jobs, "ATT"), "(reference", reference, ")")
    print("ihdp_3.csv ATC", effect_estimates("ihdp_3.csv", "treatment", [f"x{i}" for i in range(1, 26)], "ATC"),
          "(reference 4.34)")
