import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from test_script_export_lineage_builder import finished
from workbench.api import app
from workbench.data_operations import DataTransformSpecV1, apply_data_transform, preview_data_transform
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.script_export.plan import ScriptPlan, ScriptSource, ScriptStep, ScriptExportRefusal
from workbench.script_export.render import export_script
from workbench.services.script_export import _prepare


def visits():
    i = np.arange(60)
    return pd.DataFrame({
        "rowid": i, "at": pd.Timestamp("2020-01-02") + pd.to_timedelta(i//30*5, unit="h"), "x": i%30,
        "y": 3+(i%30)*np.where(i < 30, 2, -2)+np.sin(i%30), "detail": np.where(i<30, 17, -11),
        "wb_position": np.where(i<30, "early", "late"),
    })


def project(folder):
    root = create_project(folder, "Dates").root
    source = folder / "visits.dta"
    data = visits()
    data.to_stata(source, write_index=False, convert_dates={"at": "tc"}, version=118)
    result = run_workflow(root, [source], mode="auto", model_type="ols", y="y", x=["x"])
    assert result["status"] == "completed"
    form = dict(columns=list(data.columns), filters=[dict(column="at", op="eq", value="2020-01-02")])
    spec = DataTransformSpecV1(source_run_id=result["run_id"], source_node_id="stage:cleaned",
                               source_artifact_id="cleaned_dataset", operation="subset", parameters=form)
    selected = apply_data_transform(root, spec, preview_data_transform(root, spec))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/data-operations/model-run", params={"project_root": str(root)}, json={
            "source_run_id": result["run_id"], "source_node_id": selected.child_node_id,
            "source_artifact_id": selected.artifact_id, "model_type": "ols", "y": "y", "x": ["x"],
            "covariance": "robust"})
        assert response.status_code == 200, response.text
        run_id = response.json()["run_id"]
        finished(client, root, run_id)
    kept = pd.read_parquet(root/"runs"/run_id/"processed/cleaned_dataset.parquet")
    assert kept.rowid.tolist() == list(range(30))
    return root, run_id, "model:ols_1"


@pytest.fixture(scope="module")
def owner(tmp_path_factory):
    return project(tmp_path_factory.mktemp("date-pack"))


def subset(plan):
    return next(s for s in plan["steps"] if s["operation"] == "data.subset")


def execute(folder, language, zone, text=None):
    file = {"r":"analysis.R", "python":"analysis.py"}[language]
    if text is not None:
        file = "observe" + Path(file).suffix
        (folder/file).write_text(text)
    cmd = ["Rscript", "--vanilla"] if language == "r" else [sys.executable, "-B"]
    return subprocess.run([*cmd, file], cwd=folder, env=dict(os.environ, TZ=zone), capture_output=True,
                          timeout=40, text=True)


def extract(files, folder):
    for path, raw in files.items():
        (folder/path).write_bytes(raw)


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Shanghai", "UTC", "Australia/Adelaide"])
@pytest.mark.parametrize("language", ["r", "python"])
def test_verified_subset_keeps_the_same_people_before_any_downstream_snapshot(owner, tmp_path, language, zone):
    files, detail, _ = _prepare(*owner, language, False)
    extract(files, tmp_path)
    plan = json.loads(files["plan.json"])
    step = subset(plan)
    key = step["step_id"]
    assert not detail["fully_native"] and any(s["status"] == "snapshot" for s in detail["coverage"])
    original = execute(tmp_path, language, zone)
    assert original.returncode == 0, original.stderr
    if language == "r":
        probe = files["analysis.R"].decode() + f'\ncat(paste(data[["{key}"]]$rowid, collapse=","))'
    else:
        probe = files["analysis.py"].decode() + f'\nprint(",".join(map(str,data["{key}"].rowid.astype(int))))'
    observed = execute(tmp_path, language, zone, probe)
    assert observed.returncode == 0, observed.stderr
    assert observed.stdout.strip().splitlines()[-1] == ",".join(map(str, range(30)))
    with pytest.raises(ScriptExportRefusal, match="Native export unavailable"):
        _prepare(*owner, language, True)


@pytest.mark.parametrize("policy", [6, 7])
def test_release_claims_are_traced_to_the_generator_schema_and_estimation_receipt(owner, policy, tmp_path, monkeypatch):
    if policy == 6:
        with monkeypatch.context() as patch:
            patch.setattr("workbench.contracts.model.result_versions.CURRENT_FIT_POLICY", 6)
            owner = project(tmp_path)
    root, run_id, _ = owner
    recorded = json.loads((root/"runs"/run_id/"run_inputs.json").read_bytes())["form"]
    assert recorded["fit_policy_version"] == policy
    files, detail, _ = _prepare(*owner, "r", False)
    plan = json.loads(files["plan.json"])
    step = subset(plan)
    assert set(detail["required_packages"]) >= {"haven", "jsonlite"}
    assert plan["workbench_version"] != "1.8.11"
    readme = files["README.md"].decode()
    assert plan["workbench_version"] in readme and "haven" in readme
    assert f'Script format {plan["schema_version"]}' in readme
    assert f"fit policy {policy}" in readme and "engine" in readme
    assert step["expected"]["selection"]["dates"]["at"]["kind"] == "datetime"
    assert ScriptPlan.from_dict(plan).to_dict() == plan
    assert hashlib.sha256(files["analysis.R"]).hexdigest() == json.loads(files["manifest.json"])["files"]["analysis.R"]


@pytest.mark.parametrize("language", ["r", "python"])
@pytest.mark.parametrize("column", ["rowid", "y", "wb_position"])
def test_same_length_and_same_schema_cannot_substitute_other_rows_or_values(owner, tmp_path, language, column):
    files, _, _ = _prepare(*owner, language, False)
    extract(files, tmp_path)
    step = subset(json.loads(files["plan.json"]))
    source = step["inputs"][0]
    if language == "r":
        script = files["analysis.R"].decode()
        ref = f'data[["{source}"]]'
        start = f'data[["{step["step_id"]}"]] <- {ref}'
        change = (f'{ref} <- {ref}[rev(seq_len(nrow({ref}))),,drop=FALSE]' if column == "rowid" else
                  f'{ref}[["{column}"]][1] <- ' + ('"other"' if column == "wb_position" else '42'))
    else:
        script = files["analysis.py"].decode()
        ref = f"data['{source}']"
        start = f"data['{step['step_id']}'] = {ref}.copy()"
        change = (f"{ref} = {ref}.iloc[::-1].reset_index(drop=True)" if column == "rowid" else
                  f"{ref}.loc[0, '{column}'] = " + ("'other'" if column == "wb_position" else "42"))
    assert script.count(start) == 1
    run = execute(tmp_path, language, "UTC", script.replace(start, change+"\n"+start))
    assert run.returncode != 0 and "selection" in run.stderr.lower(), (run.stdout, run.stderr)


def simple_plan(directory, fmt, parameters, expected):
    path = directory / ("source."+fmt)
    source = ScriptSource("original", fmt, path.name, hashlib.sha256(path.read_bytes()).hexdigest())
    step = ScriptStep("keep", "data_operation", "data.subset", parameters, ("original",), expected=expected)
    return ScriptPlan("sample", "typed", (source,), (step,), "example", "f"*64)


@pytest.mark.parametrize("kind", ["td", "tc"])
def test_native_r_file_readers_compare_calendar_days_and_clock_times_in_declared_units(tmp_path, kind):
    frame = visits().iloc[[0, 30]].copy()
    if kind == "td":
        frame.loc[30, "at"] = pd.Timestamp("2020-01-03")
    frame.to_stata(tmp_path/"source.dta", write_index=False, convert_dates={"at":kind}, version=118)
    plan = simple_plan(tmp_path, "dta", {"filters":[dict(column="at", op="eq", value="2020-01-02")]}, {"nrows":1})
    script = export_script(plan, "r", require_native=True)
    observed = execute(tmp_path, "r", "America/New_York", script.text + '\ncat(data[["keep"]]$rowid)')
    assert observed.returncode == 0 and observed.stdout.strip() == "0", (observed.stdout, observed.stderr)
    assert "haven" in script.required_packages


def test_declared_reader_dependencies_are_language_specific(tmp_path):
    visits().to_parquet(tmp_path/"source.parquet")
    plan = simple_plan(tmp_path, "parquet", {"columns":["x"]}, {"nrows":60})
    assert "arrow" in export_script(plan, "r").required_packages
    assert "pyarrow" in export_script(plan, "python").required_packages


def committed_plan(directory, frame, parameters):
    from workbench.data_operation_registry import get_data_operation
    from workbench.script_export.builder import selection_evidence
    declaration = get_data_operation("data.subset")
    selected = declaration.run(frame, parameters)
    expected = {"nrows":len(selected), "columns":list(selected), "operation_version":declaration.operation_version,
                "selection":selection_evidence(frame, selected, declaration.execute, parameters)}
    frame.to_parquet(directory/"source.parquet", index=False)
    return simple_plan(directory, "parquet", parameters, expected), selected


@pytest.mark.parametrize("zone", [None, "America/New_York", "Asia/Kathmandu"])
@pytest.mark.parametrize("op", ["eq", "ne", "in", "not_in", "between", "is_missing", "not_missing", "gt", "le"])
def test_typed_masks_distinguish_dates_from_text_and_survive_clock_changes(zone, op, tmp_path):
    stamps = pd.date_range("2024-03-09", periods=5, tz=zone)
    data = pd.DataFrame({"clock":stamps.append(pd.DatetimeIndex([pd.NaT], tz=zone)),
                         "date_text":["2024-03-10"]*6, "code":["A", "B", "007", "汉", "05", "x"],
                         "id":np.arange(6), "n":[1., None, -.125, np.pi, 4, 1e-95]})
    spec = dict(column="clock", op=op)
    if op not in ("is_missing", "not_missing"):
        spec["value"] = ["2024-03-10", "2024-03-12"] if op in ("in", "not_in", "between") else "2024-03-10"
    params = {"filters":[spec,dict(column="date_text", op="eq", value="2024-03-10")]}
    plan, expected = committed_plan(tmp_path, data, params)
    dates = plan.steps[0].expected["selection"]["dates"]
    assert set(dates) == {"clock"} and dates["clock"]["zone"] == zone
    script = export_script(plan, "python", require_native=True)
    ns = {"__file__": str(tmp_path/script.filename)}
    exec(compile(script.text, script.filename, "exec"), ns)
    pd.testing.assert_frame_equal(ns["data"]["keep"], expected)


@pytest.mark.parametrize("params", [
    {"columns":["text"], "row_indices":[2,0]}, {"row_range":[1,3]},
    {"exclude_row_indices":[1]}, {"row_range":[0,0]}, {"equals":{"text":"007"}},
])
def test_selection_identity_is_independent_of_the_projected_values(params, tmp_path):
    data = pd.DataFrame({"text":["007"]*3, "v":[11, 11, 11]})
    plan, expected = committed_plan(tmp_path, data, params)
    from workbench.data_operation_registry import get_data_operation
    from workbench.script_export.builder import selection_evidence
    run = get_data_operation("data.subset").execute
    row_ids = plan.steps[0].expected["selection"]["sha256"]
    assert len(row_ids) == 64
    if params.get("row_indices"):
        assert row_ids != selection_evidence(data,expected,run,{**params,"row_indices":[0,2]})["sha256"]
    wrong = expected.assign(text="incorrect") if len(expected) else data
    with pytest.raises(ScriptExportRefusal, match="selection"):
        selection_evidence(data, wrong, run, params)
    program = export_script(plan, "python", require_native=True)
    ns = {"__file__": str(tmp_path/program.filename)}
    exec(compile(program.text, program.filename, "exec"), ns)
    pd.testing.assert_frame_equal(ns["data"]["keep"], expected)


@pytest.mark.parametrize("zone,day,unit", [
    ("Asia/Shanghai","2024-01-02","us"), ("America/New_York","2024-03-09","ms"),
    ("America/New_York","2024-11-02","ns"), (None,"2024-01-02","s")])
def test_new_saved_dates_preserve_every_instant_and_its_zone_while_prior_rules_stay_pinned(tmp_path, zone, day, unit):
    from workbench.data_operations.frames import write_frame_artifact, read_registered_table
    path = tmp_path / "child.csv"
    stamps = pd.date_range(day, periods=5, tz=zone)
    if unit != "s":
        stamps += pd.to_timedelta([0,1,0,0,0], unit="ms")
    frame = pd.DataFrame({"at":stamps.as_unit(unit), "v":range(5)})
    write_frame_artifact(path, frame, "csv")
    def read(file):
        return read_registered_table(tmp_path, file.name, file.read_bytes())
    current = read(path)
    pd.testing.assert_frame_equal(current, frame)
    sidecar = json.loads(path.with_suffix(".schema.json").read_bytes())
    assert sidecar["date_storage_version"] == 2
    original = tmp_path/"earlier.csv"
    original.write_bytes(path.read_bytes())
    original.with_suffix(".schema.json").write_text(json.dumps({"dtypes":sidecar["dtypes"]}))
    if zone == "Asia/Shanghai":
        assert read(original)["at"].notna().sum() == 4
        files = (original, original.with_suffix(".schema.json"))
        before = [file.read_bytes() for file in files]
        with pytest.raises(ValueError, match="earlier time format"):
            write_frame_artifact(original, frame, "csv")
        assert before == [file.read_bytes() for file in files]
        assert read(original)["at"].notna().sum() == 4
    damaged = tmp_path/"damaged.csv"
    damaged.write_text(path.read_text().replace(day, "bad-day", 1))
    damaged.with_suffix(".schema.json").write_text(json.dumps(sidecar))
    with pytest.raises(ValueError, match="at"):
        read(damaged)


def clock_frame(zone):
    frame = visits()
    date = pd.Timestamp("2024-03-09", tz=zone)
    frame["at"] = date + pd.to_timedelta(np.arange(60), unit="h") + pd.to_timedelta(frame.rowid//30, unit="ms")
    return frame


def operation_chain(folder, zone="Asia/Shanghai"):
    root = create_project(folder, "Clock").root
    frame = clock_frame(zone)
    source = folder / "moments.parquet"
    frame.to_parquet(source,index=False)
    run = run_workflow(root, [source], mode="auto", model_type="ols", y="y", x=["x"])
    assert run["status"]=="completed"
    start = DataTransformSpecV1(run["run_id"], "stage:cleaned", "cleaned_dataset", "subset",
                               {"columns":list(frame.columns)})
    effect = apply_data_transform(root, start, preview_data_transform(root,start))
    clean = DataTransformSpecV1(run["run_id"],effect.child_node_id,effect.artifact_id,"subset",
                               {"filters":[dict(column="at",op="not_missing")]})
    return root, clean, frame


@pytest.mark.parametrize("zone", ["Asia/Shanghai", "America/New_York"])
def test_two_actual_subsets_keep_every_nonmissing_clock_across_fractional_precision_and_dst(tmp_path, zone):
    from workbench.data_operations.frames import read_registered_table

    root, clean, frame = operation_chain(tmp_path, zone)
    proof = preview_data_transform(root, clean)
    assert proof.row_count_after == proof.row_count_before == len(frame)
    out = apply_data_transform(root, clean, proof)
    run = root/"runs"/clean.source_run_id
    path = next(run.glob("derived/data_operations/subset/" + out.child_node_id.split(":")[1] + "/data.csv"))
    retained = read_registered_table(run, str(path.relative_to(run)), path.read_bytes())
    assert retained.rowid.tolist() == frame.rowid.tolist()
    pd.testing.assert_series_equal(retained["at"], frame["at"])


def test_neighbouring_nanoseconds_never_alias_a_microsecond(tmp_path):
    stamps = pd.to_datetime(["2025-05-05 13:01:20.000000001", "2025-05-05 13:01:20.000000002", None])
    data = pd.DataFrame({"clock":stamps,"value":[1,-1,3]})
    plan, expected = committed_plan(tmp_path, data, {"filters":[dict(column="clock",op="eq",value=str(stamps[1]))]})
    script = export_script(plan, "python", require_native=True)
    ns = {"__file__": str(tmp_path/script.filename)}
    exec(compile(script.text,script.filename,"exec"),ns)
    pd.testing.assert_frame_equal(ns["data"]["keep"],expected)
    assert expected.value.tolist()==[-1]
    with pytest.raises(ScriptExportRefusal, match="clock.*precision"):
        export_script(plan, "r", require_native=True)


def test_clock_schema_rejects_undeclared_versions_and_incompatible_offsets(tmp_path):
    from workbench.data_operations.frames import read_registered_table
    path = tmp_path/"selection.csv"
    path.write_text("clock\n2024-03-11 00:00:00\n")
    for version in (2, 3, None, True):
        path.with_suffix(".schema.json").write_text(json.dumps({
            "dtypes":{"clock":"datetime64[ms, America/New_York]"},"date_storage_version":version}))
        with pytest.raises(ValueError, match="clock|storage version"):
            read_registered_table(tmp_path, path.name, path.read_bytes())


def test_stata_converts_daily_snapshot_strings_before_comparing_real_time(tmp_path):
    from workbench.data_operation_registry import get_data_operation
    from workbench.script_export.builder import selection_evidence
    d = visits()
    d["at"] = d["at"].dt.floor("D") + pd.to_timedelta(d.rowid//30,unit="D")
    d.to_csv(tmp_path / "source.csv",index=False)
    options = {"filters":[dict(column="at", op="eq", value="2020-01-02")]}
    action = get_data_operation("data.subset")
    table = action.run(d,options)
    expected = {"nrows":30, "columns":list(d), "selection":selection_evidence(d,table,action.execute,options)}
    plan = simple_plan(tmp_path,"csv",options,expected)
    code = export_script(plan,"stata",require_native=True)
    assert "confirm string variable at" in code.text and "cofd(" in code.text and "clock(" in code.text

def test_new_transform_cannot_reuse_the_old_unversioned_date_artifact(tmp_path):
    from workbench.data_operations.transforms import _prepare_data_transform, preview_fingerprint

    root, clean, frame = operation_chain(tmp_path)
    spec = DataTransformSpecV1(clean.source_run_id, "stage:cleaned", "cleaned_dataset", "subset",
                               {"columns":list(frame.columns)})
    fresh, output, source, secondary = _prepare_data_transform(root, spec)
    previous = preview_fingerprint({
        "spec": spec.to_dict(), "source_sha256": source.digest, "secondary_source_sha256": None,
        "schema_before": fresh.schema_fingerprint_before, "schema_after": fresh.schema_fingerprint_after,
        "row_count_after": len(output),
    }, source, secondary)
    assert fresh.fingerprint != previous
    assert clean.source_node_id != f"data-subset:{previous[:32]}"

@pytest.mark.parametrize("invalid", ["2024-03-10 02:30", "2024-11-03 01:30"])
def test_ambiguous_or_missing_local_times_require_an_explicit_offset(tmp_path, invalid):
    from workbench.script_export.builder import _date_key
    clock = {"zone":"America/New_York", "unit":"us"}
    with pytest.raises(ScriptExportRefusal, match="unambiguous"):
        _date_key(invalid, "arrival", clock)
    stamps = pd.date_range("2024-11-03 00:30", freq="h", periods=4, tz=clock["zone"])
    frame = pd.DataFrame({"arrival":stamps,"row":range(len(stamps))})
    for row in (1,2):
        plan, selected = committed_plan(tmp_path, frame, {"filters":[dict(column="arrival", op="eq", value=str(stamps[row]))]})
        assert list(selected.row)==[row]
        script = export_script(plan,"python")
        ns = {"__file__":str(tmp_path/script.filename)}
        exec(compile(script.text,script.filename,"exec"),ns)
        pd.testing.assert_frame_equal(ns["data"]["keep"],selected)
