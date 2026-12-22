"""`workbench analyze` runs any catalog operation through the manual service."""
from __future__ import annotations

import json

import pandas as pd
import pytest
from typer.testing import CliRunner

from tests.test_cli_data_operations import source
from workbench.cli import app

WIDE = {"COLUMNS": "400"}


def invoke(*args):
    return CliRunner().invoke(app, list(map(str, args)), env=WIDE)


def target(tmp_path):
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0], "y": [2.0, 1.0, 4.0, 3.0, 6.0, 5.0]})
    return source(tmp_path, frame)


def spearman_args(root, run_id, node, artifact, options=None):
    spec = {"input_mode": "typed", "column_bindings": {"x": "x", "y": "y"}, "options": options or {}}
    return ["analyze", "run", "nonparametric.spearman", root, "--run", run_id, "--node", node,
            "--artifact", artifact, "--spec", json.dumps(spec)]


def test_list_and_describe_read_the_catalog():
    listing = invoke("analyze", "list", "--json")
    assert listing.exit_code == 0, listing.output
    operations = {item["id"]: item for item in json.loads(listing.stdout)}
    assert operations["nonparametric.spearman"]["name"] == "Spearman correlation"
    assert operations["data.import"]["runs_here"] is False
    described = json.loads(invoke("analyze", "describe", "nonparametric.spearman").stdout)
    options = described["spec_schema"]["properties"]["options"]["properties"]
    assert options["missing_policy"]["enum"] == ["complete_case_v1", "reject"]


def test_analyze_works_without_importing_the_agent_or_http_routes(tmp_path):
    import subprocess
    import sys

    commands = r"""
import json, sys
sys.modules["workbench.agent"] = None
from typer.testing import CliRunner
from workbench.cli import app

def call(*args, refuse=False):
    result = CliRunner().invoke(app, ["analyze", *args], env={"COLUMNS": "400"})
    if refuse:
        assert result.exit_code and "its own entry" in result.output, result.exception
        return
    if result.exception:
        raise AssertionError(result.output) from result.exception
    return json.loads(result.stdout)

run = json.load(sys.stdin)
call("run", "data.import", *run[2:], refuse=True)
assert any(i["id"] == run[1] and i["runs_here"] for i in call("list", "--json"))
assert call("describe", run[1])["spec_schema"]["properties"]["options"]
preview = call(*run)
words = call(*run[:-1], 'input_mode=typed column_bindings.x=x column_bindings.y=y options={}')
assert words == preview and preview["status"] == "awaiting_confirmation"
args = ["confirm", run[2], "--request-id", preview["request_id"], "--preview-id", preview["preview_id"],
        "--fingerprint", preview["fingerprint"]]
done = call(*args)
assert done["status"] == "completed" and done["steps"][0]["artifact_refs"] and call(*args) == done
upload = call(*run[:3], "--file", sys.argv[1], *run[-2:])
assert upload["status"] == "awaiting_confirmation" and upload["target"]["upload_sha256"]
assert not any(k.startswith(("workbench.agent.", "workbench.http.", "workbench.llm.")) for k in sys.modules)
"""
    args = spearman_args(*target(tmp_path))[1:]
    csv = tmp_path / "raw.csv"
    csv.write_text("x,y\n1,3\n2,8\n3,5\n4,9\n5,7\n6,4\n")
    subprocess.run([sys.executable, "-B", "-c", commands, csv], text=True, input=json.dumps(args, default=str), check=True)


def test_analyze_requires_one_unambiguous_source_before_storing_a_file(tmp_path):
    root, *_ = target(tmp_path)
    invalid = tmp_path / "file.txt"
    invalid.write_text("x,y\n")
    store = root / "data" / "uploads"
    before = set(store.iterdir()) if store.exists() else set()
    args = ("analyze", "run", "statistical.explore", root)
    for flags in (("--file", invalid), ("--file", invalid, "--run", "other"), ("--upload", "aa"),
                  ("--filename", "a.csv"), ("--file", invalid, "--filename", "a.csv")):
        assert invoke(*args, *flags).exit_code
    assert set(store.glob("*")) == before, "refuse unsupported or mixed sources before storing bytes"


def test_run_previews_and_confirm_executes_the_pinned_plan(tmp_path):
    root, run_id, node, artifact = target(tmp_path)
    preview = invoke(*spearman_args(root, run_id, node, artifact))
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.stdout)
    assert plan["status"] == "awaiting_confirmation"
    done = invoke("analyze", "confirm", root, "--request-id", plan["request_id"],
                  "--preview-id", plan["preview_id"], "--fingerprint", plan["fingerprint"])
    assert done.exit_code == 0, done.output
    result = json.loads(done.stdout)
    assert result["status"] == "completed"
    assert result["steps"][0]["operation_id"] == "nonparametric.spearman" and result["steps"][0]["artifact_refs"]


def test_refusals_are_specific_and_nonzero(tmp_path):
    root, run_id, node, artifact = target(tmp_path)
    unknown = invoke("analyze", "run", "no.such", root, "--run", run_id, "--node", node, "--artifact", artifact)
    assert unknown.exit_code != 0 and "unknown operation" in unknown.output
    dedicated = invoke("analyze", "run", "data.import", root, "--run", run_id, "--node", node, "--artifact", artifact)
    assert dedicated.exit_code != 0 and "its own entry" in dedicated.output
    outside = invoke(*spearman_args(root, run_id, node, artifact, {"missing_policy": "drop"}))
    assert outside.exit_code != 0 and "missing_policy" in outside.output
    bad = invoke("analyze", "run", "nonparametric.spearman", root, "--run", run_id, "--node", node,
                 "--artifact", artifact, "--spec", "[1]")
    assert bad.exit_code != 0 and "JSON object" in bad.output


def test_native_preview_rejects_a_window_larger_than_the_selected_dataset(tmp_path):
    root, run_id, node, artifact = target(tmp_path)
    spec = {"input_mode": "frame", "column_bindings": {"time_col": "x", "return_columns": ["y"]},
            "options": {"window": 7}}
    result = invoke("analyze", "run", "quant.rolling_risk", root, "--run", run_id, "--node", node,
                    "--artifact", artifact, "--spec", json.dumps(spec))
    assert result.exit_code == 2, result.output
    assert "OPERATION_INVALID" in result.stderr and "window must be an integer from 2 to 6" in result.stderr


def confirm(root, plan):
    return invoke("analyze", "confirm", root, "--request-id", plan["request_id"],
                  "--preview-id", plan["preview_id"], "--fingerprint", plan["fingerprint"])


@pytest.fixture
def failed_local_level(tmp_path, monkeypatch):
    from workbench import native_time_series

    def forbid_provider(*args, **kwargs):
        pytest.fail("CLI analysis must not construct a model provider")

    monkeypatch.setattr("workbench.agent.model.OpenAICompatibleModelAdapter.__init__", forbid_provider)
    root, run_id, node, artifact = source(tmp_path, pd.DataFrame({"t": [1, 2, 3, 4], "y": [2.0, 3.5, 1.5, 4.0]}))
    spec = {"input_mode": "frame", "column_bindings": {"time_col": "t", "outcome": "y"},
            "options": {"process_variance": 0.2, "observation_variance": 0.5,
                        "initial_mean": 0.0, "initial_variance": 1.0}}
    args = ("analyze", "run", "time_series.local_level", root, "--run", run_id, "--node", node,
            "--artifact", artifact, "--spec", json.dumps(spec))
    preview = invoke(*args)
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.stdout)
    assert plan["status"] == "awaiting_confirmation"
    with monkeypatch.context() as unavailable:
        # Exercise the real missing-build check without altering the shared build or its loader cache.
        unavailable.setattr(native_time_series, "default_output", lambda _: tmp_path / "missing-build")
        unavailable.setattr(native_time_series, "_load_once", native_time_series._load_once.__wrapped__)
        failed = confirm(root, plan)
    assert failed.exit_code == 1, failed.output
    result = json.loads(failed.stdout)
    assert result["status"] == "failed" and result["request_id"] == plan["request_id"]
    assert "TIME_SERIES_NATIVE_BUILD_MISSING" in result["steps"][0]["error"]
    return root, args, failed


def test_failed_run_replay_preserves_json_and_reports_how_to_retry(failed_local_level):
    root, args, failed = failed_local_level
    result = json.loads(failed.stdout)
    events = root / "workbench" / "workflows" / f"{result['workflow_id']}.jsonl"
    previous_events = events.read_bytes()
    replay = invoke(*args)
    assert replay.exit_code == 1, replay.output
    assert json.loads(replay.stdout) == result
    assert events.read_bytes() == previous_events
    for response in (failed, replay):
        assert f"error: operation failed: {result['steps'][0]['error']}" in response.stderr
        assert "new --request-id" in response.stderr


def test_new_request_executes_verified_native_fixture_and_completed_replays(failed_local_level):
    from workbench import native_time_series
    from workbench.graph_store import GraphStore
    from workbench.native_build import default_output, manifest_path

    receipt = manifest_path(default_output(native_time_series._MODULE))
    if not receipt.is_file():
        pytest.skip("Explicit native build required for time_series")
    root, args, failed = failed_local_level
    retry_args = (*args, "--request-id", "retry-local-level")
    preview = invoke(*retry_args)
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.stdout)
    assert plan["status"] == "awaiting_confirmation" and plan["request_id"] == "retry-local-level"
    done = confirm(root, plan)
    assert done.exit_code == 0, done.output
    result = json.loads(done.stdout)
    assert result["status"] == "completed"
    assert result["operation_record_id"] != json.loads(failed.stdout)["operation_record_id"]
    ref = result["steps"][0]["node_refs"][0]
    graph = GraphStore(root / "runs").read(ref["run_id"])
    saved = json.loads((root / "runs" / ref["run_id"] / graph.nodes[ref["node_id"]].payload_ref).read_text())
    assert saved["result"]["engine"]["build_identity_sha256"] == json.loads(receipt.read_text())["build_identity_sha256"]
    assert saved["result"]["forecast"]["steps"] == 1
    for replay in (invoke(*retry_args), confirm(root, plan)):
        assert replay.exit_code == 0 and replay.stdout == done.stdout and not replay.stderr


def test_spec_words_are_typed_like_json(tmp_path):
    root, run_id, node, artifact = target(tmp_path)
    as_json = spearman_args(root, run_id, node, artifact)
    as_words = [*as_json[:-1], "input_mode=typed column_bindings.x=x column_bindings.y=y"]
    first, second = invoke(*as_json), invoke(*as_words)
    assert first.exit_code == 0 and second.exit_code == 0, (first.output, second.output)
    assert json.loads(first.stdout)["status"] == json.loads(second.stdout)["status"]
    refused = invoke(*as_json[:-1], "input_mode")
    assert refused.exit_code != 0 and "describe nonparametric.spearman" in refused.output

