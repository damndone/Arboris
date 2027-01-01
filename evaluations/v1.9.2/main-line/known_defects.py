"""Smallest reproductions of the known defects of the v1.9.2 main line. It submits real analyses and changes nothing else.

    PYTHONPATH=backend .venv/bin/python evaluations/v1.9.2/main-line/known_defects.py

A setting that a person declares must be used or refused. Each line compares an analysis that declares a sampling
design with the same analysis without it: equal numbers mean that the design was dropped without a word. The exit
status is the number of defects that remain.
"""
import json
import sys
import tempfile
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from workbench.api import app

ROWS = 1200
DESIGN = {"survey_strata_col": "stratum", "survey_psu_col": "psu"}
OUTCOMES = {"ols": "amount", "logit": "chosen", "probit": "chosen", "poisson": "visits", "quantile_regression": "amount",
            "ordinal_logit": "level", "multinomial_logit": "level", "glm:binomial": "chosen", "glm:poisson": "visits"}


def drawn():
    random = np.random.default_rng(5)
    data = pd.DataFrame({"x1": random.normal(size=ROWS), "stratum": np.arange(ROWS) % 2, "psu": np.arange(ROWS) % 50})
    shared = random.normal(size=50)[data.psu]
    data["amount"] = 1 + 0.5 * data.x1 + shared + random.normal(size=ROWS)
    data["chosen"] = (0.5 * data.x1 + shared + random.logistic(size=ROWS) > 0).astype(int)
    data["visits"] = random.poisson(np.exp(0.3 * data.x1 + 0.4 * shared))
    data["level"] = pd.cut(data.amount, 3, labels=False)
    data["weight"] = np.where(data.chosen == 1, 6.0, 1.0)
    return data


class Product:
    def __init__(self, folder, data):
        self.client = TestClient(app, base_url="http://127.0.0.1")
        self.root = self.client.post("/projects", json={"parent": folder, "name": "defects"}).json()["project_root"]
        self.csv = data.to_csv(index=False).encode()

    def coefficients(self, **settings):
        """The coefficients that the analysis saved, or None when it was refused."""
        reply = self.client.post("/runs", data={"project_root": self.root, "mode": "auto", "x": "x1", **settings},
                                 files={"file": ("data.csv", self.csv, "text/csv")})
        if reply.status_code >= 400:
            return None
        run, where = reply.json()["run_id"], {"project_root": self.root}
        while (state := self.client.get(f"/runs/{run}", params=where).json()["status"]) in ("running", "queued"):
            time.sleep(0.05)
        if state != "completed":
            return None
        saved = (json.loads(path.read_text()) for path in sorted(Path(self.root, "runs", run, "model_results").glob("*.json")))
        return next((part["coefficients"] for part in saved if part.get("coefficients")), None)


def main():
    warnings.simplefilter("ignore")
    remaining = 0
    local = Path(__file__).resolve().parents[3] / "local"
    with tempfile.TemporaryDirectory(dir=local, prefix="known-defects-") as folder:
        product = Product(folder, drawn())
        for model, outcome in OUTCOMES.items():
            plain = product.coefficients(model_type=model, y=outcome)
            for words, extra in (("design without a weight", DESIGN), ("design and weight", {**DESIGN, "sampling_weight": "weight"})):
                given = product.coefficients(model_type=model, y=outcome, **extra)
                dropped = plain is not None and given == plain
                remaining += dropped
                print(f"{'STILL THERE' if dropped else 'fine':<12}{model:<21}{words:<25}"
                      f"{'same numbers as without the design' if dropped else 'refused' if given is None else 'used'}")
        accepted = product.coefficients(mode="no_such_mode", y="amount") is not None
        remaining += accepted
        print(f"{'STILL THERE' if accepted else 'fine':<12}{'mode=no_such_mode':<46}{'accepted without a word' if accepted else 'refused'}")
    return remaining


if __name__ == "__main__":
    sys.exit(main())
