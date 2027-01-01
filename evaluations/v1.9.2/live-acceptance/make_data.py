"""Write the synthetic tables of the live acceptance and the reference answers, with NumPy only.

Run: python make_data.py OUTPUT_DIRECTORY. The product computes none of the references.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

OUT = Path(sys.argv[1])
N = 60


def write(name: str, columns: dict) -> dict:
    rows = zip(*columns.values(), strict=True)
    text = ",".join(columns) + "\n" + "".join(",".join(str(value) for value in row) + "\n" for row in rows)
    (OUT / name).write_text(text)
    return {"rows": len(next(iter(columns.values()))), "sha256": hashlib.sha256(text.encode()).hexdigest()}


def ols(outcome, *predictors) -> dict:
    design = np.column_stack([np.ones(len(outcome)), *predictors]).astype(float)
    n, k = design.shape
    inverse = np.linalg.inv(design.T @ design)
    beta = inverse @ design.T @ outcome
    residual = outcome - design @ beta
    leverage = np.einsum("ij,jk,ik->i", design, inverse, design)

    def errors(weight):
        return np.sqrt(np.diag(inverse @ (design.T * weight) @ design @ inverse))

    r2 = 1 - residual @ residual / np.sum((outcome - outcome.mean()) ** 2)
    return {"n": n, "coefficients": beta.tolist(), "hc3": errors((residual / (1 - leverage)) ** 2).tolist(),
            "hc1": errors(residual ** 2 * n / (n - k)).tolist(),
            "unadjusted": np.sqrt(np.diag(inverse) * (residual @ residual) / (n - k)).tolist(),
            "r_squared": r2, "r_squared_adj": 1 - (1 - r2) * (n - 1) / (n - k), "max_leverage": leverage.max()}


OUT.mkdir(parents=True, exist_ok=True)
rng = np.random.default_rng(20261225)
training, age, year = (np.arange(N) % 6 == 0).astype(int), rng.integers(20, 61, N), 2019 + np.arange(N) % 4
noise = rng.normal(0, 1, N) * (1.5 + 2.5 * training + 0.05 * (age - 20))
wage = np.round(18 + 2.4 * training + 0.12 * age + 0.6 * (year - 2019) + noise, 2)
files = {"training_wages.csv": write("training_wages.csv", {
    "worker_id": np.arange(1, N + 1), "wage": wage, "training": training, "age": age, "year": year})}

group = np.array(["a", "b"])[np.arange(40) % 2]
group[6] = "solo"
dose = rng.integers(1, 13, 40)
score = np.round(20 + 0.8 * dose + 2 * (group == "b") + rng.normal(0, 3, 40), 1)
files["clinic_groups.csv"] = write("clinic_groups.csv", {"score": score, "dose": dose, "group": group})

first, second = np.round(rng.laplace(size=(2, 100)), 6)
files["paired_sensors.csv"] = write("paired_sensors.csv", {
    "sensor_a": np.concatenate([first, second]), "sensor_b": np.concatenate([second, first])})

older = age >= 30
short, long = ols(wage, training, age), ols(wage, training, age, year)
reference = {
    "files": files,
    "wage_on_training_age": short,
    "wage_on_training_age_year": long,
    "change_after_adding_year": {key: long[key] - short[key] for key in ("r_squared", "r_squared_adj")},
    "age_30_or_more": {"wage_on_training_age": ols(wage[older], training[older], age[older]),
                       "wage_on_training_age_year": ols(wage[older], training[older], age[older], year[older])},
    "row_that_fits_itself_in_clinic_groups": 7,
}
(OUT / "reference.json").write_text(json.dumps(reference, indent=1) + "\n")
