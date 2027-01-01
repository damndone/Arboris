import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import RunRequests
from workbench.api import app
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.user_missing import code_mask


def test_review_row_marks_and_fitted_sample_agree_even_when_counts_cannot_distinguish_them(tmp_path):
    root = create_project(tmp_path, "codes").root
    rows = [(20 * group + i, code, x, x * slope + x**2 / 90)
            for group, (code, slope) in enumerate((("007", -6), ("7", 6), ("A", 0)))
            for i in range(20) for x in [i - 9.5]]
    src = tmp_path / "input.csv"
    pd.DataFrame(rows, columns=["idx", "code", "x", "y"]).to_csv(src, index=False)
    original = run_workflow(root, [src], mode="explicit", model_type="ols", y="y",
                            x=["x", "code"], covariance="robust")["run_id"]
    params = {"project_root": str(root)}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for code, start, slope in (("007", 0, 3), (7, 20, -3)):
            values = {"code": [code]}
            def snapshot():
                return {p: p.read_bytes() for p in (root / "runs").rglob("*") if p.is_file()}

            before = snapshot()
            preview = client.post(f"/runs/{original}/datasets/missing-preview", params=params,
                                  json={"codes": values, "types": {"code": "string"}})
            assert preview.status_code == 200, preview.text
            assert snapshot() == before, "Review missing codes without modifying the analysis."
            assert preview.json()["matches"] == {"code": {"count": 20, "rows": [start + 1, start + 2, start + 3]}}
            response = client.post(f"/runs/{original}/metadata", params=params,
                                   json={"labels": {"user_missing_values": values}})
            child = response.json()["run_id"]
            assert RunRequests(client).wait(root, child) == "completed"
            page = client.get(f"/runs/{child}/datasets/rows", params={
                **params, "node_id": "stage:raw", "sort_by": "idx", "descending": True}).json()
            removed = set(range(start, start + 20))
            assert {page["rows"][i]["idx"] for i in page["declared_missing"]["code"]} == removed
            folder = root / "runs" / child
            data = pd.read_parquet(folder / "processed/cleaned_dataset.parquet")
            assert set(data.idx) == set(range(60))
            assert set(data.idx[data.code.isna()]) == removed
            assert set(data.idx[data.code.notna()]) == set(range(60)) - removed
            fit = json.loads((folder / "model_results/ols_1.json").read_bytes())
            assert fit["nobs"] == 40
            assert fit["coefficients"]["x"]["estimate"] == pytest.approx(slope, abs=1e-13)
            assert fit["coefficients"]["x"]["std_error"] == pytest.approx(0.6606899820573573, abs=1e-14)
        for key, kind in (("idx", "string"), ("absent", "numeric")):
            error = client.post(f"/runs/{original}/datasets/missing-preview", params=params,
                                json={"codes": {key: [7]}, "types": {key: kind}})
            assert error.status_code == 422 and key in error.text
        assert len(list((root / "runs").iterdir())) == 3


def test_literal_codes_preserve_whitespace_boolean_and_range_lookalikes():
    values = pd.Series(["7", "007", "7.0", " 7", "7..8", None], dtype="string")
    assert code_mask(values, ["007", " 7", "7..8"]).fillna(False).tolist() == [False, True, False, True, True, False]
    assert code_mask(pd.Series([True, False]), ["True"]).tolist() == [True, False]
    assert not code_mask(values.iloc[:0], ["7"]).any()
    assert code_mask(pd.Series([7, 7, 7]), [{"low": 6, "high": 7}]).all()
