"""Completed product Logit compared with an independent base R binomial GLM."""
from pathlib import Path

import numpy as np
import pytest

from workbench.artifacts import read_json
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


@pytest.fixture(scope="module")
def fitted(tmp_path_factory):
    project = create_project(tmp_path_factory.mktemp("finite-change"), "logit")
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    outcome = run_workflow(project.root, [source], mode="auto", model_type="logit",
                           y="yb", x=["x1", "x2", "x3"])
    assert outcome["status"] == "completed", outcome
    root = project.root / "runs" / outcome["run_id"]
    return root, read_json(root / kernel_relative_path("logit_1"))


@pytest.mark.parametrize("increment,estimate,se", [
    (1, 0.1430096938076186, 0.019174499202823346),
    (-0.5, -0.0829860481925567, 0.012599646211048025),
    (0, 0, 0),
])
def test_logit_finite_change_r_oracle(fitted, increment, estimate, se):
    from workbench.estimation_v2.finite_change import logit_average_change

    out = logit_average_change(*fitted, variable="x1", increment=increment)
    np.testing.assert_allclose([out["estimate"], out["std_error"]], [estimate, se],
                               rtol=0, atol=1e-10)
    assert out["nobs"] == fitted[1]["nobs"]
    if increment == 0:
        assert out["estimate"] == out["std_error"] == 0
        assert "ci_lower" not in out and "ci_upper" not in out
    else:
        # qnorm(.975) with the independent R point estimate and delta SE above.
        half_width = 1.959963984540054 * se
        np.testing.assert_allclose([out["ci_lower"], out["ci_upper"]],
                                   [estimate - half_width, estimate + half_width],
                                   rtol=0, atol=1e-10)
        assert out["level"] == 0.95
        assert out["interval_method"] == "pointwise_delta_wald"
        assert out["distribution"] == "z" and "df" not in out


def test_student_interval_uses_kernel_df():
    from workbench.estimation_v2.finite_change import _pointwise_interval

    result = _pointwise_interval({"reference_distribution": "t", "df_resid": 4}, -0.1, 0.02)
    # qt(.975, 4) = 2.77644510519779.
    np.testing.assert_allclose([result["ci_lower"], result["ci_upper"]],
                               [-0.1555289021039558, -0.0444710978960442],
                               rtol=0, atol=1e-10)
    assert result["distribution"] == "t" and result["df"] == 4


@pytest.mark.parametrize("kernel", [
    {}, {"reference_distribution": "unknown"},
    *[{"reference_distribution": "t", "df_resid": df}
      for df in (None, 0, -1, "4", True, 10**400, float("inf"), float("nan"))],
])
def test_interval_requires_registered_reference(kernel):
    from workbench.estimation_v2.finite_change import _pointwise_interval

    assert _pointwise_interval(kernel, -0.1, 0.02) == {}


def test_logit_finite_change_refuses_foreign_coefficients(fitted):
    from workbench.estimation_v2.finite_change import logit_average_change

    root, kernel = fitted
    with pytest.raises(ValueError, match="MODEL_BINDING_CHANGED"):
        logit_average_change(root, dict(kernel, params=[1]*len(kernel["params"])),
                             variable="x1", increment=1)


@pytest.mark.parametrize("variable,increment,code", [
    ("x1", float("nan"), "INVALID_SPEC"),
    ("x1", True, "INVALID_SPEC"),
    ("Intercept", 1, "DESIGN_MISMATCH"),
    ("yb", 1, "DESIGN_MISMATCH"),
])
def test_logit_shift_refuses_invalid_input(fitted, variable, increment, code):
    from workbench.estimation_v2.finite_change import logit_average_change

    with pytest.raises(ValueError, match=code):
        logit_average_change(*fitted, variable=variable, increment=increment)


def test_missing_native_build_names_rebuild_command(fitted, tmp_path, monkeypatch):
    from workbench import native_build
    from workbench.estimation_v2.finite_change import library, logit_average_change

    library.cache_clear()
    monkeypatch.setattr(native_build, "default_output", lambda module: tmp_path)
    with pytest.raises(native_build.NativeBuildError, match="native/estimation/build.py"):
        logit_average_change(*fitted, variable="x1", increment=1)


def test_unlabeled_predictor_preserves_original_units(fitted):
    from workbench.estimation_v2.finite_change import logit_average_change

    result = logit_average_change(*fitted, variable="x2", increment=10000)
    assert result["outcome"] == "yb"
    assert result["outcome_label"] is None
    assert result["variable_label"] is None
    assert result["increment"] == 10000


@pytest.mark.parametrize("other_label,expected", [
    (" 收入 ", None), ("收入(元)", None), ("家庭规模", "收入（千元）"),
])
def test_only_unique_source_labels_accompany_column_names(tmp_path, other_label, expected):
    from workbench.estimation_v2.finite_change import logit_average_change

    project = create_project(tmp_path, "duplicate-labels")
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    run = run_workflow(project.root, [source], mode="auto", model_type="logit", y="yb",
                       x=["x1", "x2", "x3"],
                       labels={"variable_labels": {"yb": "参加培训", "x1": "收入（千元）",
                                                   "x2": other_label, "x3": "其他列标签"}})
    assert run["status"] == "completed", run
    root = project.root / "runs" / run["run_id"]
    result = logit_average_change(root, read_json(root / kernel_relative_path("logit_1")),
                                  variable="x1", increment=1)
    assert (result["outcome"], result["outcome_label"]) == ("yb", "参加培训")
    assert (result["variable"], result["variable_label"]) == ("x1", expected)
    assert "其他列标签" not in result.values()


def test_shift_is_bit_identical_across_reader_batch_boundaries(tmp_path, monkeypatch):
    import json
    from workbench.estimation_v2 import finite_change
    from workbench.postestimation import PostestimationRefusal

    source = tmp_path / "batch-input.csv"
    rng = np.random.default_rng(702)
    np.savetxt(source, np.column_stack([rng.binomial(1, 0.45, 1403), rng.normal(size=1403)]),
               delimiter=",", header="yb,x1", comments="")
    project = create_project(tmp_path, "multi-batch")
    run = run_workflow(project.root, [source], mode="auto", model_type="logit", y="yb", x=["x1"])
    assert run["status"] == "completed", run
    root = project.root / "runs" / run["run_id"]
    kernel = read_json(root / kernel_relative_path("logit_1"))
    assert kernel["nobs"] == 1403
    expected = finite_change.logit_average_change(root, kernel, variable="x1", increment=-0.5)
    original = finite_change.visit_completed_model_sample

    def split_batches(root, kernel, consume):
        def split(frame):
            for start in range(0, len(frame), 11):
                consume(frame.iloc[start:start + 11])
        return original(root, kernel, split)

    monkeypatch.setattr(finite_change, "visit_completed_model_sample", split_batches)
    assert finite_change.logit_average_change(root, kernel, variable="x1", increment=-0.5) == expected

    # The reader has already visited 1403 rows (including a full native
    # reduction block) when its final digest check detects this mismatch.
    index_path = root / "artifacts_index.json"
    index = read_json(index_path)
    dataset, = (item for item in index["artifacts"]
                if item["artifact_type"] == "processed_data" and item["path"].endswith(".parquet"))
    dataset["sha256"] = "0" * 64
    index_path.write_text(json.dumps(index))
    with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_CHANGED"):
        finite_change.logit_average_change(root, kernel, variable="x1", increment=-0.5)


@pytest.mark.parametrize("levels,event", [
    ({"0": "未续约", "1": "续约"}, "续约"),
    ({"0": "续约", "1": "未续约"}, "未续约"),
    ({"0": "yes", "1": " Yes "}, None),
    ({"0": "续约"}, None),
    ({"0": "未续约", "1": "续约", "1.0": "其他"}, None),
    ({}, None),
])
def test_fixed_change_emits_only_unambiguous_numeric_event(tmp_path, levels, event):
    from workbench.estimation_v2.finite_change import logit_average_change

    project = create_project(tmp_path, "binary-event")
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    run = run_workflow(project.root, [source], mode="auto", model_type="logit", y="yb",
                       x=["x1", "x2", "x3"], labels={"value_labels": {"yb": levels}})
    assert run["status"] == "completed", run
    root = project.root / "runs" / run["run_id"]
    result = logit_average_change(root, read_json(root / kernel_relative_path("logit_1")),
                                  variable="x1", increment=1)
    if event is None:
        assert "outcome_event_label" not in result
    else:
        assert result["outcome_event_label"] == event
