import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from consistency_cases import analysis, wide_data
from workbench.app import app
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.orchestrator._report_build import _build_descriptive_stats, _build_variable_importance
from workbench.profiling import profile_frame
from workbench.services.dataset_view import dataset_variables, load_dataset
from workbench.statistical_exploration import (
    ExplorationSpec, StatisticalExplorationValidationError, execute_exploration, exploration_fingerprint,
)


CORRELATION = .2869095208785023
SD = .82107082725596003


def summary(frame, operation="summarize_detail", **options):
    return execute_exploration(frame, ExplorationSpec(operation, ("x",), options=options))["variables"]["x"]


def correlation(frame):
    spec = ExplorationSpec("corr", ("x", "y"), options={"missing_policy": "listwise"})
    return execute_exploration(frame, spec)["pairs"][0]["r"]


@pytest.mark.parametrize("origin", [0, 10**15, 2**52, 2**53, 2**55, -2**56, 2**63+4])
@pytest.mark.parametrize("order", ["original", "reverse", "sorted"])
def test_summary_and_correlation_use_variation_not_the_absolute_level(origin, order):
    data = wide_data()
    data["x"] = [origin + int(i % 3) for i in data.idx]
    data = data if order == "original" else data.iloc[::-1] if order == "reverse" else data.sort_values("x")
    assert correlation(data) == pytest.approx(CORRELATION, abs=1e-14)
    assert summary(data, "summarize")["std_dev"] == pytest.approx(SD, abs=1e-14)
    for version in ("v1", "v2"):
        detail = summary(data, percentile_engine_version=version)
        assert detail["mean"] == detail["percentiles"]["p50"] == origin+1
        assert detail["sum"] == 90*(origin+1)
        assert detail["smallest"] == [origin]*4 and detail["largest"] == [origin+2]*4
        assert detail["variance"] == pytest.approx(SD**2, abs=1e-14)
        assert detail["skewness"] == pytest.approx(0, abs=1e-14)
        assert detail["kurtosis"] == pytest.approx(1.5, abs=1e-14)


def test_grouped_complete_samples_use_their_own_origin_and_keep_missing_flags():
    data = wide_data(2**55).astype({"x": "Int64"})
    data["group"] = data.idx // 45
    data.loc[45:, "x"] -= 2**56
    data.loc[[2, 47], "x"] = pd.NA
    spec = ExplorationSpec("summarize_detail", ("x",), options={"group_by": "group"})
    groups = execute_exploration(data, spec)["groups"]
    assert len(groups) == 2
    for i, group in enumerate(groups):
        item = group["variables"]["x"]
        assert item["obs"] == 44
        assert item["percentiles"]["p50"] == (1-2*i)*2**55 + 1
        sample = data.loc[data.group == i, "x"].dropna()
        assert item["std_dev"] == pytest.approx((sample-sample.min()).std(), abs=1e-14)


def test_profiles_and_report_fallbacks_cannot_reverse_a_correlation():
    data = wide_data(2**55)
    profile = profile_frame(data)
    assert profile["correlations"]["x"]["y"] == pytest.approx(CORRELATION, abs=1e-14)
    assert profile["columns"]["x"]["std"] == pytest.approx(SD, abs=1e-14)
    assert profile["columns"]["x"]["mean"] == 2**55+1
    row = next(r for r in _build_descriptive_stats(data) if r["column"] == "x")
    assert row["mean"] == 2**55+1 and row["std"] == round(SD, 4)
    assert row["max"] == 2**55+2
    result = _build_variable_importance({}, "y", ["x"], frame=data)
    assert result[0]["correlation"] == round(CORRELATION, 3)


def test_saved_recipe_freezes_the_historical_numerical_rule():
    data = wide_data()
    new = ExplorationSpec("corr", ("x", "y"), options={"missing_policy": "listwise"})
    old_spec = dict(new.to_dict())
    old_spec.pop("numerical_version", None)
    old = ExplorationSpec.from_dict(old_spec)
    assert old.to_dict() == old_spec
    assert exploration_fingerprint("a"*64, old) != exploration_fingerprint("a"*64, new)
    assert execute_exploration(data, old)["pairs"][0]["r"] == data[["x", "y"]].corr().iloc[0, 1]
    assert execute_exploration(data, new)["numerical_version"] == 2
    with applying_fit_policy({"fit_policy_version": 6}):
        assert profile_frame(data)["correlations"]["x"]["y"] == data[["x","y"]].corr().iloc[0,1]
    with pytest.raises(StatisticalExplorationValidationError, match="(?i)version"):
        ExplorationSpec.from_dict({**old_spec, "numerical_version": 999})


def derive_options(p, sign):
    return dict(source_column="x", percentile=p, comparison=sign, output_name=f"flag{p}{sign}")


@pytest.mark.parametrize("p,sign", [(25, "lte"), (50, "gte"), (50, "lte")])
def test_preview_saved_recipe_csv_and_parquet_preserve_exact_rows(tmp_path, p, sign):
    data = wide_data(2**55)
    run, _ = analysis(tmp_path, data)
    project = run.parent.parent
    context = dataset_variables(project, run.name, "stage:cleaned")
    assert next(row["mean"] for row in context["variables"] if row["name"] == "x") == 2**55+1
    artifacts = json.loads((run / "artifacts_index.json").read_bytes())["artifacts"]
    source = next(a["artifact_id"] for a in artifacts if a["path"] == "processed/cleaned_dataset.parquet")
    options = derive_options(p, sign)
    request = dict(source_run_id=run.name, source_node_id="stage:cleaned", source_artifact_id=source,
                   operation="derive_boolean", selected_columns=["x"], options=options)
    boundary = 2**55 + int(p == 50)
    chosen = data.idx[data.x.ge(boundary) if sign == "gte" else data.x.le(boundary)].tolist()
    with TestClient(app, base_url="http://127.0.0.1") as client:
        def call(name, payload):
            response = client.post("/statistical-explorations/" + name, params=dict(project_root=str(project)), json=payload)
            assert response.status_code == 200, response.text[:400]
            return response.json()
        preview = call("preview", request)
        assert preview["spec"]["numerical_version"] == 2
        result = preview["preview"]["result"]
        assert result["derived"]["threshold"] == boundary
        assert result["derived"]["counts"]["true"] == len(chosen)
        saved = call("confirm", {**request, "preview_fingerprint": preview["preview"]["fingerprint"]})
    assert saved["result"] == result and saved["derived"]["threshold"] == boundary
    receipt = saved["derived"]
    recipe = json.loads((run / receipt["recipe_path"]).read_bytes())
    assert recipe["definition"]["threshold"] == boundary
    assert recipe["spec"]["numerical_version"] == 2
    child = json.loads((run / "graph.json").read_bytes())["nodes"][receipt["child_node_id"]]
    assert str(boundary) in json.dumps(child)
    assert pd.read_parquet(run / "processed/cleaned_dataset.parquet").x.tolist() == data.x.tolist()
    assert child["payload_ref"] == receipt["artifact_path"]
    _, reopened = load_dataset(project, run.name, receipt["child_node_id"])
    for loaded in (pd.read_csv(run / receipt["artifact_path"]), reopened):
        assert loaded.x.tolist() == data.x.tolist()
        assert loaded.idx[loaded[options["output_name"]].astype(bool)].tolist() == chosen


@pytest.mark.parametrize("origin", [2**53, -(2**54)])
@pytest.mark.parametrize("direction", ["gte", "lte"])
def test_half_integer_boundary_can_be_compared_without_rounding_either_neighbor(origin, direction):
    data = pd.DataFrame(dict(x=pd.Series([origin, origin+1, None], dtype="Int64")))
    result = execute_exploration(data, ExplorationSpec("derive_boolean", ("x",), options=derive_options(50, direction)))
    definition = result["derived"]
    assert definition["preview"] == [direction == "lte", direction == "gte", None]
    assert definition["counts"] == {"true": 1, "false": 1, "missing": 1}
    expected = f"{origin}.5" if origin >= 0 else f"{origin+1}.5"
    assert definition["threshold"] == summary(data)["percentiles"]["p50"] == expected


@pytest.mark.parametrize("derive", [True, False])
def test_workflows_bind_the_same_half_integer_cut_to_the_derived_column_and_group(tmp_path, derive):
    from test_workflow_runtime import (
        _compile, _frame, _source_project, build_workflow_step_executor, dependent_step, workflow_step,
    )

    frame = _frame()
    frame["size"] = 2**54 + np.arange(len(frame))
    project, run, table = _source_project(tmp_path, frame)
    rule = dict(source_column="size", comparison="lte", percentile=50, output_name="low")
    operation = "statistical.derive_boolean" if derive else "statistical.derived_group_summarize"
    options = {"recipes": [rule]} if derive else {"groups": [rule], "summarize_columns": ["outcome"]}
    steps = [workflow_step("detail", "statistical.explore", {"operation": "summarize_detail",
                                                             "selected_columns": ["size"]}),
             dependent_step("use", operation, ["detail"], options)]
    draft = _compile((run, table), frame, workflow_id="halves", steps=steps)
    execute = build_workflow_step_executor(project, draft)
    previous = execute(draft.steps[0], {})
    second = execute(draft.steps[1], {"detail": previous})
    if derive:
        path, = (project / "runs" / run / "derived/statistical_exploration").glob("*/data.csv")
        data = pd.read_csv(path)
        np.testing.assert_array_equal(data.low, np.arange(len(frame)) < len(frame) // 2)
    else:
        assert second.row_counts["low"] == len(frame) // 2


def test_midpoint_near_the_limit_of_half_integer_precision_with_a_distant_tail():
    data = pd.DataFrame({"x": [0, 2**52, 2**52+1, 2**52+2]})
    request = ExplorationSpec("derive_boolean", ("x",), options=derive_options(50, "gte"))
    result = execute_exploration(data, request)
    assert result["derived"]["threshold"] == f"{2**52}.5"
    assert result["derived"]["preview"] == [False, False, True, True]


def test_there_is_no_implicit_zero_for_missing_or_constant_columns():
    data = pd.DataFrame({"x": [np.nan]*5, "y": 3})
    assert correlation(data) is None
    assert summary(data)["std_dev"] is None
    assert correlation(data.fillna(1)) is None
    with pytest.raises(StatisticalExplorationValidationError, match="nonmissing.*x"):
        execute_exploration(data, ExplorationSpec("derive_boolean", ("x",), options=derive_options(50, "gte")))


@pytest.mark.parametrize("t0,y0", [(2**55, 0), (0, 2**55), (-2**56, 2**55)])
@pytest.mark.parametrize("repeated", [False, True])
def test_period_means_plotted_positions_and_bounded_trends_share_coordinates(tmp_path, monkeypatch, t0, y0, repeated):
    from workbench import visualization as plots
    from workbench.artifacts import sha256_file
    from workbench.figure_context import _mean_series, _time_trend_payload, series_summary

    time = np.arange(40)
    data = pd.DataFrame(dict(date=t0+time, amount=y0+2*time+1))
    source = pd.concat([data, data], ignore_index=True) if repeated else data
    source.to_parquet(tmp_path / "data.parquet")
    (tmp_path / "run_inputs.json").write_text(json.dumps({"form": {"time_col": "date", "fit_policy_version": 7}}))
    captured = []

    def save(fig, *args, **kwargs):
        axis = fig.axes[0]
        captured.append((axis.lines[0].get_xydata(), axis.get_xlabel(), axis.lines[0].get_label()))
        fig.savefig(tmp_path / "trend.png", **kwargs)
        plots.plt.close(fig)

    monkeypatch.setattr(plots, "_save", save)
    plots._plot_time_trend(source, ["amount"], "date", tmp_path, tmp_path, {})
    points, time_label, value_label = captured[0]
    np.testing.assert_array_equal(points - points[0], np.column_stack([time, 2*time]))
    if t0:
        assert str(t0+19) in time_label
    if y0:
        assert str(y0+40) in value_label
    figure = {"path": "trend.png", "sha256": sha256_file(tmp_path / "trend.png")}
    record = {"path": "data.parquet", "sha256": sha256_file(tmp_path / "data.parquet")}
    payload = _time_trend_payload(tmp_path, record, mean_series=_mean_series(tmp_path, figure))
    for item in (series_summary(data, "date", ["amount"]), payload["summary"]["observations"]):
        row = item["series"]["amount"]
        assert row["trend"]["slope"] == pytest.approx(2., abs=1e-12)
        assert row["std"] == pytest.approx(23.38090388900024, abs=1e-12)
        assert row["mean"] == y0+40 and row["min"] == y0+1 and row["max"] == y0+79
        assert row["change_in_bin_mean"] == 78
        assert row["bins"][0]["time_start"] == t0
    assert payload["rows"]["observations"]["rows"][0] == {"date": t0, "amount": y0+1}


@pytest.mark.parametrize("sign", [-1, 1])
def test_adjacent_ranks_must_not_round_towards_the_distant_end_even_after_centering(sign):
    end = 2**53+4
    values = pd.Series([0, end, end+1, end+2], dtype="Int64")*sign
    data = pd.DataFrame({"x": values})
    key = f"{end}.5" if sign > 0 else f"{-end}.5"
    for version in ("v1", "v2"):
        assert summary(data, percentile_engine_version=version)["percentiles"]["p50"] == key
    for direction in ("gte", "lte"):
        spec = ExplorationSpec("derive_boolean", ("x",), options=derive_options(50, direction))
        record = execute_exploration(data, spec)["derived"]
        assert record["threshold"] == key
        assert record["preview"] == [(i >= 2) == ((sign > 0) == (direction == "gte")) for i in range(4)]


@pytest.mark.parametrize("dtype,raw", [
    ("Int64", [-(2**63), -6, -3, 1, 2, 4, 8, 2**63-1]),
    ("UInt64", [0, 1, 2**63, 2**63+1, 2**64-2, 2**64-1]),
    ("Int64", [0, 1, 2**60, 2**60+1]),
    ("Int64", [-(2**60), -(2**60)+1, 0, 2**60]),
    ("UInt64", [0, 2**55, 2**63, 2**63+2**55]),
])
@pytest.mark.parametrize("engine", ["v1", "v2"])
def test_integer_ranks_and_moments_survive_the_full_column_range(dtype, raw, engine):
    from fractions import Fraction
    from math import sqrt

    n = len(raw)
    frame = pd.DataFrame({"x": pd.Series([*reversed(raw), None], dtype=dtype)})
    result = summary(frame, percentile_engine_version=engine)
    simple = summary(frame, "summarize")
    assert all(result[key] == value for key, value in simple.items())
    assert result["obs"] == n and result["sum"] == sum(raw)
    assert result["smallest"] == raw[:4] and result["largest"] == raw[-4:]
    assert result["min"] == raw[0] and result["max"] == raw[-1]
    mean = Fraction(sum(raw), n)
    assert abs(Fraction(result["mean"]) - mean) < Fraction(1, 10**15)
    moments = {k: sum((x-mean)**k for x in raw)/n for k in (2, 3, 4)}
    variance = moments[2]*n/(n-1)
    skewness = float(moments[3])/float(moments[2])**1.5
    assert result["variance"] == float(variance)
    assert result["std_dev"] == sqrt(float(variance))
    assert result["skewness"] == pytest.approx(skewness, rel=1e-15, abs=0)
    assert result["kurtosis"] == float(moments[4]/moments[2]**2)
    profile = profile_frame(frame)["columns"]["x"]
    assert profile["mean"] == result["mean"] and profile["std"] == result["std_dev"]
    row, = _build_descriptive_stats(frame)
    assert row["std"] == round(result["std_dev"], 4) and row["min"] == raw[0] and row["max"] == raw[-1]
    assert row["mean"] == (round(result["mean"], 4) if isinstance(result["mean"], float) else result["mean"])
    assert profile["skewness"] == pytest.approx(sqrt(n*(n-1))/(n-2)*skewness, rel=1e-15, abs=0)
    for name, level in result["percentiles"].items():
        k, rem = divmod(n*int(name[1:]), 100)
        assert Fraction(level) == (raw[k] if rem else Fraction(raw[k]+raw[k-1], 2))
    for direction in ("gte", "lte"):
        definition = ExplorationSpec("derive_boolean", ("x",), options=derive_options(50, direction))
        result_flag = execute_exploration(frame, definition)["derived"]
        assert result_flag["threshold"] == result["percentiles"]["p50"]
        assert result_flag["preview"] == [(i < n//2) == (direction == "gte") for i in range(n)]+[None]
    combined = pd.concat([frame.assign(group="a"), frame.iloc[::-1].assign(group="b")], ignore_index=True)
    grouped = execute_exploration(combined, ExplorationSpec(
        "summarize_detail", ("x",), options={"group_by": "group", "percentile_engine_version": engine}))
    assert [row["variables"]["x"] for row in grouped["groups"]] == [result, result]
    with pytest.raises(StatisticalExplorationValidationError, match="only 1 group"):
        execute_exploration(frame.assign(group="a"), ExplorationSpec(
            "summarize_detail", ("x",), options={"group_by": "group"}))


@pytest.mark.parametrize("dtype", ["Int64", "UInt64"])
def test_signed_and_unsigned_summaries_remain_exact_across_native_batches(dtype):
    from math import sqrt

    m = 2**63
    values = [0, 1, m-2, m-1] if dtype == "Int64" else [0, 1, 2*m-2, 2*m-1]
    repeats = 16385
    frame = pd.DataFrame({"x": pd.Series(values*repeats, dtype=dtype)})
    result = summary(frame)
    assert result["sum"] == sum(values)*repeats
    assert result["mean"] == result["percentiles"]["p50"] == f"{values[-1]//2}.5"
    assert result["skewness"] == 0
    assert result["std_dev"] == sqrt((values[-1]**2 + (values[-1]-2)**2)*repeats/(2*(len(frame)-1)))


def test_compute_exact_integer_dispersion_without_claiming_an_unsafe_correlation():
    frame = pd.DataFrame({"x": [0, 1, 2**60], "y": [0, 2, 1]})
    with pytest.raises(ValueError, match="x.*origin"):
        correlation(frame)
    profile = profile_frame(frame)
    assert profile["columns"]["x"]["std"] and profile["correlations"]["x"]["y"] is None
    assert "x" in profile["columns"]["x"]["unavailable_reason"]
    item, = _build_variable_importance({}, "y", ["x"], frame=frame)
    assert item["correlation"] is None and "x" in item["correlation_note"]
    supplied = {"correlations": {"results": [{"variables": ["x","y"], "effect": {"r": .33}, "p_value": .01}]}}
    item, = _build_variable_importance(supplied, "x", ["y"], frame=frame)
    assert item["correlation"] is None and item["best_p_value"] is None and "x" in item["correlation_note"]
    with applying_fit_policy({"fit_policy_version": 6}):
        prior, = _build_variable_importance(supplied, "x", ["y"], frame=frame)
        assert prior["correlation"] == .33 and prior["best_p_value"] == .01
    legacy = ExplorationSpec("summarize_detail", ("x",), numerical_version=1)
    old = execute_exploration(frame, legacy)["variables"]["x"]
    assert old["sum"] == float(2**60)
    assert summary(frame)["sum"] == 2**60+1


@pytest.mark.parametrize("origin,spell", [(0, ""), (2**53, ".0"), (-(2**55), "e0"), (2**63+4, "")])
def test_upload_preview_exposes_the_same_exact_sample_summary_as_exploration(tmp_path, origin, spell):
    from test_upload_preview_tabular import _preview
    from workbench.projects import create_project
    project = create_project(tmp_path, "sample")
    raw = "i,x\n" + "".join(f"{i},{origin+i%3}{spell}\n" for i in range(90)) + "90,\n"
    res = _preview(project.root, "offset.csv", raw.encode())
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["rows"][1]["x"] == origin+1 and data["rows"][-1]["x"] is None
    assert data["sample_summary"]["x"] == {
        "obs": 90, "unique": 3, "mean": origin+1, "std": pytest.approx(SD, abs=1e-15, rel=0),
    }, "Use the typed sample and exact moments before passing numeric previews to JavaScript"


@pytest.mark.parametrize("mask", [[-1], [{"low": -2, "high": -1}], ["-1"]])
def test_upload_summary_excludes_only_declared_codes_and_preserves_fractional_means(mask):
    from workbench.upload_preview import preview_columns
    origin = 2**55
    frame = pd.DataFrame({"v": pd.array([origin, origin+1, -1, None], dtype="Int64"), "count": [None, 1, None, None]})
    original = frame.copy()
    meta = preview_columns(frame, {"v": mask})
    assert meta["sample_summary"]["v"] == {"obs": 2, "unique": 2, "mean": f"{origin}.5", "std": np.sqrt(.5)}
    assert meta["sample_summary"]["count"]["std"] is None
    pd.testing.assert_frame_equal(original, frame)


@pytest.mark.parametrize("origin,spell", [(2**55+1, ".0"), (-2**55-1, "e0"), (2**63+3, "")])
@pytest.mark.parametrize("n", [1, 3])
def test_upload_preserves_exact_singletons_and_constant_columns(tmp_path, origin, spell, n):
    from test_upload_preview_tabular import _preview
    from workbench.projects import create_project
    project = create_project(tmp_path, "constant")
    raw = "i,x\n" + "".join(f"{i},{origin}{spell}\n" for i in range(n)) + f"{n},\n"
    res = _preview(project.root, "constant.csv", raw.encode())
    assert res.status_code == 200, res.text
    data = res.json()
    assert [row["x"] for row in data["rows"]] == [origin]*n + [None]
    assert data["sample_summary"]["x"] == {
        "obs": n, "unique": 1, "mean": origin, "std": None if n == 1 else 0,
    }, "Preserve the exact level even for constant columns and distinguish unobserved spread from zero"
