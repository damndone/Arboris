"""Verify integer-preserving operations, the selected rows and HC1 against independent fits."""
import json
import sys

import numpy as np
import pandas as pd

from references import compare, directory
from test_v192_integer_promotion import _edge, _fit_inputs, _side
from workbench.column_types import applying
from workbench.data_operation_registry import get_data_operation
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.tabular_io import prepare_export
from workbench.user_missing import code_mask


def vector(values):
    return ["." if pd.isna(v) else str(int(v)) for v in values]


def check(folder, saved=None):
    vectors = {}
    primary = pd.DataFrame({"key": range(1, 9)})
    primary.to_csv(folder / "primary.csv", index=False)
    for label, kind in (("signed", "int64"), ("unsigned", "uint64")):
        high = _edge(kind)
        right = _side(kind, [high, high-1, 2**53+1, 2**53, 0, int(np.iinfo(kind).min), 7])
        right.to_csv(folder / (label + ".csv"), index=False)
        left = primary.astype({"key": kind})
        assert not right.token.to_numpy(copy=False).flags.c_contiguous
        joined = get_data_operation("merge").run(left, {"keys": ["key"], "how": "left"}, right)
        appended = get_data_operation("append").run(left, {"schema_policy": "union"}, right)
        lag = get_data_operation("lag").run(right, {"columns": ["token"], "lags": [1]})
        masked = prepare_export(right, {"user_missing_values": {"token": [0]}}, "csv").data
        for key, values in (("joined", joined.token), ("stacked", appended.token),
                            ("lagged", lag.token_lag1), ("masked", masked.token)):
            vectors[label + "_" + key] = vector(values)
    data = _fit_inputs()
    code = str(2**53 + 1)
    data.assign(code=code).to_csv(folder / "sample.csv", index=False)
    source = folder / "study.csv"
    data.to_csv(source, index=False)
    project = create_project(folder, "SyntheticDigits").root
    result = run_workflow(project, [source], mode="auto", model_type="ols", x=["x"], y="y", covariance="robust",
                          labels={"user_missing_values": {"x": [code]}})
    assert result["status"] == "completed"
    fits = {}
    runs = [("exact", 3, project / "runs" / result["run_id"])]
    if saved:
        runs.append(("legacy", 2, saved))
    for label, version, root in runs:
        inputs = json.loads((root / "run_inputs.json").read_bytes())
        assert inputs["form"]["column_types_version"] == version
        model = json.loads((root / "model_results/ols_1.json").read_bytes())
        assert model["covariance_estimator"] == "HC1"
        with applying(version):
            kept = data.loc[~code_mask(data.x, [code]), "id"]
        assert model["nobs"] == len(kept)
        vectors[label + "_rows"] = vector(kept)
        coeff = model["coefficients"]
        fits[label] = [coeff[k][field] * scale for field in ("estimate", "std_error")
                       for k, scale in (("Intercept", 1), ("x", 2**48))]
        print(label, "rows", len(kept), "intercept, slope per 2^48 units, HC1 standard errors", fits[label])
    (folder / "product.json").write_text(json.dumps({**vectors, **fits}))
    for program, rows in compare(folder, "integers"):
        assert set(rows) == set(vectors) | set(fits) | {"legacy", "legacy_rows"}
        for key, values in vectors.items():
            assert rows[key] == values, (program, key)
        print(program, sum(map(len, vectors.values())), "exact cells and row identities")
        for key, fit in fits.items():
            error = max(abs(x-y) for x,y in zip(fit, map(float, rows[key]), strict=True))
            print(program, key, "maximum absolute error", error)
            assert error < 1e-12


if __name__ == "__main__":
    from pathlib import Path

    check(directory(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
