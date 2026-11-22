import numpy as np
import pandas as pd
import pytest

from workbench import statistical_tests, stats_v2


@pytest.mark.parametrize("counts,expected", [
    ([[1, 9], [11, 3]], (8.4, .0037522101008738433, 1)),
    ([[3, 4, 5], [7, 12, 2]], (4.787244897959184, .09129836048598904, 2)),
    ([[4, 4], [4, 5]], (0., 1., 1)),
])
def test_native_contingency_against_r(counts, expected):
    assert hasattr(stats_v2, "chi_square")
    table = np.array(counts)
    result = stats_v2.chi_square(table)
    assert result == pytest.approx(expected, rel=1e-12, abs=0)
    assert result == stats_v2.chi_square(np.asfortranarray(table))


@pytest.mark.parametrize("table", [
    [[0, 0], [1, 2]], [[1, -1], [1, 1]], [[1.5, 2], [3, 4]],
    [[1, 2]], [[2**53, 1], [1, 1]], [[1, 0], [2, 0]],
])
def test_native_contingency_rejects_invalid_counts(table):
    with pytest.raises(ValueError):
        stats_v2.chi_square(table)


def test_named_and_automatic_chi_square_preserve_family_selection():
    frame = pd.DataFrame([("A", "x")] + [("A", "y")] * 9 +
                         [("B", "x")] * 11 + [("B", "y")] * 3 + [("B", None)],
                         columns=["a", "b"])
    contract = statistical_tests.TEST_FAMILIES["chi_square"].request
    options = {"numerical_engine_version": "v2"}
    for named in [True, False]:
        args = {**contract.kernel_arguments(options, named=named), "analysis_columns": list(frame)}
        if named:
            payload = statistical_tests.run_named_statistical_test(frame, family="chi_square", **args)
        else:
            payload = statistical_tests.run_statistical_tests(frame, **args)["chi_square"]
        row, = payload["results"]
        assert row["nobs"] == 24
        assert row["numerical_engine_version"] == "v2"
        assert row["statistic"] == pytest.approx(8.4)
        assert row["p_value"] == pytest.approx(.0037522101008738433, rel=1e-12)
    legacy = statistical_tests.run_named_statistical_test(frame, family="chi_square", analysis_columns=list(frame))
    assert "numerical_engine_version" not in legacy["results"][0]


def test_confirmed_chi_square_operation_uses_selected_engine(tmp_path):
    from fastapi.testclient import TestClient
    from tests.test_data_column_cast import _source_project
    from workbench.app import app

    frame = pd.DataFrame({"a": ["a"] * 10 + ["b"] * 14, "b": list("x" + "y" * 9 + "x" * 11 + "y" * 3)})
    root, run, _ = _source_project(tmp_path, frame)
    client = TestClient(app, base_url="http://127.0.0.1")
    params = {"project_root": str(root)}
    preview = client.post("/operations/run", params=params, json={
        "mode": "preview", "request_id": "chi-v2",
        "target": {"kind": "dataset_node", "run_id": run, "node_id": "stage:source", "artifact_id": "source_data"},
        "steps": [{"step_id": "chi", "operation_id": "test.chi_square", "spec": {
            "input_mode": "frame", "column_bindings": {"columns": ["a", "b"]},
            "options": {"numerical_engine_version": "v2"},
        }}],
    })
    assert preview.status_code == 200, preview.text
    confirmation = {key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}
    response = client.post("/operations/run", params=params, json={"mode": "confirm", **confirmation})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed", response.json()
    ref, = response.json()["steps"][0]["artifact_refs"]
    artifact = client.get(f"/runs/{run}/artifacts/{ref['artifact_id']}", params=params)
    assert artifact.status_code == 200
    row, = artifact.json()["result"]["result"]["results"]
    assert row["numerical_engine_version"] == "v2"
    assert row["statistic"] == pytest.approx(8.4, rel=1e-12)


def test_seeded_contingencies_agree_with_v1_and_repeat_exactly():
    from scipy.stats import chi2_contingency

    rng = np.random.default_rng(192)
    for shape in [(2, 2), (2, 5), (5, 3), (8, 12)]:
        for _ in range(16):
            table = rng.integers(1, 20, size=shape)
            result = stats_v2.chi_square(table)
            assert result == pytest.approx(chi2_contingency(table)[:3], rel=1e-10, abs=0)
            assert result == stats_v2.chi_square(table)


def test_nearly_balanced_large_counts_retain_the_integer_residual():
    # Exact for two matched rows whose third column exchanges one count.
    n = 2**50
    table = [[n - 1, n, n + 1], [n + 1, n, n - 1]]
    assert stats_v2.chi_square(table)[0] == 4 / n
