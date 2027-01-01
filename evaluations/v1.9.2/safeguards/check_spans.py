"""Compare event support, coefficients, cluster standard errors and the average effect."""
import json
import sys

import numpy as np

from references import compare, directory
from test_v192_event_span import norm, run_sa_did, sparse, with_half_period


def check(folder):
    cases = dict(regular=sparse(3), short=sparse(5), sparse=sparse(513), remote=sparse(10**12),
                 before=sparse(-(10**12)), fraction=with_half_period())
    cells = {}
    for key, data in cases.items():
        data[["unit", "year", "cohort", "y"]].to_csv(folder / (key + ".csv"), index=False)
        result = run_sa_did(norm(data.copy()), cluster_var=None, method_version=2, B=20, honest_did=True)
        tracks = result.pop("honest_did")
        assert tracks["rm"]["status"] == tracks["sd"]["status"]
        valid = int(tracks["rm"]["status"] == "ok")
        assert valid == (key == "regular")
        if not valid:
            assert tracks["rm"]["status"] == "not_available" and tracks["sd"]["reason"] == tracks["rm"]["reason"]
        cells[key + "_continuous"] = [valid]
        primary = run_sa_did(norm(data.copy()), cluster_var=None, method_version=2, B=20, honest_did=False)
        assert json.dumps(result, allow_nan=False) == json.dumps(primary, allow_nan=False)
        dynamic = result["aggregations"]["dynamic"]
        for j, row in enumerate(zip(dynamic["event_time"], dynamic["estimate"], dynamic["se"], strict=True), 1):
            cells[f"{key}_{j}"] = list(row)
        overall = result["aggregations"]["simple"]
        cells[key+"_att"] = [overall["overall"], overall["overall_se"]]
        print(key, len(data), len(dynamic["event_time"]), cells[key+"_att"], tracks["rm"]["status"], flush=True)
    (folder / "product.json").write_text(json.dumps(cells))
    for program, reference in compare(folder, "spans"):
        assert reference.keys() == cells.keys()
        errors = []
        for key, expected in cells.items():
            numeric = np.array(reference[key], dtype=float)
            assert len(numeric) == len(expected) and np.isfinite(numeric).all()
            if len(expected) != 2:
                assert expected[0] == numeric[0], (program, key)
            if len(expected) > 1:
                errors.append(np.abs(numeric[-2:] - np.array(expected[-2:])))
        largest = np.max(errors, axis=0)
        print(program, len(cases), "support checks", len(errors), "estimate and SE pairs, maximum errors", largest)
        assert np.max(largest) < 1e-9


if __name__ == "__main__":
    check(directory(sys.argv[1]))
