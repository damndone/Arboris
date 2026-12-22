"""Discrete data for the PC reference checks: random DAGs over 2 to 4 levels, and a latent common cause that makes
pcalg mark conflicting orientations.

python3 tests/fixtures/discrete_causal_graph/cases.py OUT writes each case as OUT/<name>.csv and the G-square
spot checks as OUT/g2_tests.csv; generate_oracle.R reads them and writes oracle.json, which records each CSV's
SHA-256 so that a change in the generated data fails the test instead of comparing other data.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ALPHAS = (0.05, 0.01)


def _random_dag(seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(1000 + seed)
    p = int(rng.integers(4, 9))
    n = int(rng.choice([60, 200, 800, 3000]))
    levels = rng.integers(2, 5, p)
    order = rng.permutation(p)
    data = np.zeros((n, p), dtype=int)
    for position, column in enumerate(order):
        parents = [order[i] for i in range(position) if rng.random() < 0.4]
        score = rng.normal(size=n) * 0.7
        for parent in parents:
            score += rng.normal() * data[:, parent] * 1.2 + (data[:, parent] == levels[parent] - 1) * rng.normal()
        cuts = np.quantile(score, np.linspace(0, 1, levels[column] + 1)[1:-1])
        data[:, column] = np.searchsorted(cuts, score)
    return pd.DataFrame(data, columns=[f"v{j}" for j in range(p)])


def _latent_cause(seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(77 + seed)
    n = [300, 1500, 5000, 400, 2000, 800][seed]
    a, latent, d = rng.integers(0, 2, n), rng.integers(0, 2, n), rng.integers(0, 2, n)

    def noisy(values, share, levels):
        return np.where(rng.random(n) < share, rng.integers(0, levels, n), values)

    b = noisy(a + latent, 0.15, 3)
    c = noisy(latent + d, 0.15, 3)
    e = noisy((c > 0).astype(int), 0.3, 2)
    return pd.DataFrame({"a": a, "b": b, "c": c, "d": d, "e": e})


def cases() -> dict[str, pd.DataFrame]:
    found = {f"dag{seed}": _random_dag(seed) for seed in range(24)}
    found.update({f"latent{seed}": _latent_cause(seed) for seed in range(6)})
    return found


def g2_tests(found: dict[str, pd.DataFrame]) -> pd.DataFrame:
    rng = np.random.default_rng(5)
    rows = []
    for name, frame in found.items():
        p = frame.shape[1]
        for _ in range(4):
            x, y = (int(v) for v in rng.choice(p, 2, replace=False))
            rest = [k for k in range(p) if k not in (x, y)]
            given = sorted(int(v) for v in rng.choice(rest, int(rng.integers(0, min(4, len(rest)) + 1)), replace=False))
            rows.append({"case": name, "x": x, "y": y, "given": " ".join(map(str, given))})
    return pd.DataFrame(rows)


def csv_bytes(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False, lineterminator="\n").encode()


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    found = cases()
    digests = {}
    for name, frame in found.items():
        (out / f"{name}.csv").write_bytes(csv_bytes(frame))
        digests[name] = hashlib.sha256(csv_bytes(frame)).hexdigest()
    (out / "g2_tests.csv").write_bytes(csv_bytes(g2_tests(found)))
    (out / "manifest.json").write_text(json.dumps({"sha256": digests, "alphas": ALPHAS}, indent=1) + "\n")
