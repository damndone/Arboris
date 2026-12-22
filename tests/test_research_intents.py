"""One declaration, normal review, real stored outputs, no model or network."""
import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _execute_tool
from tests.test_manual_operations import _confirm, client
from tests.test_v192_agent_chain_two_period import confirm, design_fixture
from workbench.research_intents import catalog, lookup, preview, summary

DID = {"design": "difference_in_differences", "group": "city", "time": "period",
       "outcome": "deposits", "treated_group": "A", "post_period": "after"}


def data(repeat=8):
    return pd.DataFrame([(city, period, value + d) for city, period, value in [
        ("A", "before", 10), ("A", "after", 19), ("B", "before", 12), ("B", "after", 14)]
        for d in range(repeat)], columns=["city", "period", "deposits"])


def target(case):
    return {"kind": "dataset_node", "run_id": case.run_id, "node_id": "stage:source", "artifact_id": case.artifact_id}


def check(receipt, fit):
    assert receipt["intent"] == dict(DID, control_group="B", pre_period="before")
    values = {item["label"]: item["value"] for item in receipt["results"] if item["refs"]}
    assert values["Treated change"] == 9 and values["Control change"] == 2
    assert values["Difference in differences"] == 7
    if fit:
        assert values["OLS interaction"] == pytest.approx(7)
        assert values["Unadjusted standard error"] == pytest.approx(3 ** .5)
    else:
        assert len(values) == 7 and "descriptive" in str(receipt["assumptions"])


@pytest.mark.parametrize("change", ["confirm", "corrupt", "redirect"])
def test_new_project_research_uses_one_immutable_upload(tmp_path, client, change):
    import json

    from tests.test_cli_analyze import invoke
    from workbench.projects import create_project

    root = create_project(tmp_path, "Unfitted").root
    csv = tmp_path / "data.csv"
    data().to_csv(csv, index=False)
    args = ("analyze", "research", root, "--intent", json.dumps(DID))
    first = invoke(*args, "--file", csv)
    assert first.exit_code == 0, first.output
    cli = json.loads(first.stdout)
    sha = cli["target"]["upload_sha256"]
    assert json.loads(invoke(*args, "--upload", sha, "--filename", csv.name).stdout) == cli

    def preview_upload(sheets):
        source = dict(kind="upload", filename=csv.name, upload_sha256=sha, sheet_names=sheets)
        return client.post("/research/preview", params={"project_root": str(root)},
                           json=dict(request_id="new", target=source, intent=DID))

    assert preview_upload(["ignored"]).status_code == 422, "never drop a selected sheet silently"
    draft = preview_upload([]).json()
    assert draft["target"] == cli["target"] and draft["steps"] == cli["steps"]
    assert draft["confirmation_required"] and _confirm(client, root, dict(draft, fingerprint="other")).status_code == 409
    assert not list((root / "runs").iterdir())
    if change == "confirm":
        done = _confirm(client, root, draft).json()
        check(done["research"], True)
        runs = set((root / "runs").iterdir())
        assert root / "runs" / draft["target"]["run_id"] in runs
        assert _confirm(client, root, draft).json() == done
        assert set((root / "runs").iterdir()) == runs
    else:
        stored = root / "data" / "uploads" / sha
        stored.rename(tmp_path / "original")
        if change == "redirect":
            stored.symlink_to(csv)
        else:
            stored.write_bytes(b"changed")
        assert _confirm(client, root, draft).status_code == 409, "verify the local source at confirmation"
        assert not list((root / "runs").iterdir())


def test_real_stdio_to_local_approval_and_receipts(tmp_path, monkeypatch, client):
    from workbench.mcp_client import connect

    case = design_fixture(tmp_path, monkeypatch, data())
    root = str(case.project_root)
    assert client.get("/research/intents").json() == {"intents": catalog()}
    with connect(root, case.run_id, "stage:source", case.artifact_id) as mcp:
        response = mcp.call_tool("arboris_preview_" + DID["design"], DID)
        assert not response["isError"], response
        ref = response["structuredContent"]["request_id"]
        query = {"project_root": root, "request_id": ref}
        draft = client.get("/research/preview", params=query).json()
        assert draft["confirmation_required"] and not draft["operation_record_id"]
        assert _confirm(client, root, dict(draft, fingerprint="changed")).status_code == 409
        done = _confirm(client, root, draft).json()
        assert done["status"] == "completed", done
        check(done["research"], True)
        assert lookup(root, ref) == done
        status = mcp.call_tool("arboris_status", {"request_id": ref})["structuredContent"]
        assert status["status"] == "completed" and "results" not in status and "fingerprint" not in status


@pytest.mark.parametrize("repeat", [1, 4])
def test_descriptive_only_and_bad_roles(tmp_path, monkeypatch, client, repeat):
    case = design_fixture(tmp_path, monkeypatch, data(repeat))
    root = str(case.project_root)
    body = {"request_id": "study", "target": target(case), "intent": DID}

    def submit(intent):
        return client.post("/research/preview", params={"project_root": root}, json=dict(body, intent=intent))

    for change in ({"time": "city"}, {"post_period": "unknown"}, {"treated_group": True}, {"steps": []}):
        assert submit(dict(DID, **change)).status_code == 422
    draft = submit(DID).json()
    assert submit(dict(DID, treated_group="B")).status_code == 409
    done = _confirm(client, root, draft).json()
    check(done["research"], False)


def test_agent_uses_the_same_declared_operation(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, data())
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": DID}
    result = _execute_tool(case, "run_operation", args)
    assert result.ok and result.output["requires_confirmation"], result
    manual = preview(case.project_root, target(case), DID, "compare")
    proposal = result.output["proposal"]
    assert proposal["preconditions"]["research"] == manual["research"]
    assert [step["spec"] for step in proposal["changes"]["steps"]] == [s["spec"] for s in manual["steps"]]
    from unittest.mock import patch
    from workbench.data_operations import casts

    with patch.object(casts, "_read_frame", wraps=casts._read_frame) as decode:
        record = confirm(case, result)

    if int(pd.__version__.split(".")[0]) >= 3 or pd.options.mode.copy_on_write is True:
        paths = [call.args[0] for call in decode.call_args_list]
        assert len(paths) == len(set(paths)) > 0, "decode each consecutive verified source once per confirmation"
    assert record.status == "completed", record.error
    check(summary(case.project_root, record.preconditions["research"], record), True)
    from copy import deepcopy
    from dataclasses import replace
    changes = deepcopy(record.changes)
    fit = next(step for step in changes["steps"] if step["step_id"] == "fit")
    spec = fit["spec"]
    assert spec.pop("source") == {"from_step": "did_interaction", "output": "produced_dataset"}
    check(summary(case.project_root, manual["research"], replace(record, changes=changes)), True)
    spec["source"] = {"from_step": "did_post", "output": "produced_dataset"}
    assert "results" not in summary(case.project_root, manual["research"], replace(record, changes=changes))
    results = case.orchestrator.context_provider.executed_workflow_results(record)
    check(results[-1]["research"], True)
    from workbench.agent.operation_outcome import outcome_text, results_text

    message = outcome_text({"status": "completed", "results": results, "operation_id": record.operation_id})
    assert "Unadjusted standard error" in message and "Difference in differences" in message
    assert len(message) < len(results_text([{k: v for k, v in step.items() if k != "research"} for step in results]))


def test_role_errors_locate_conflicts_and_unavailable_columns_without_echoing_values(tmp_path, monkeypatch, client):
    case = design_fixture(tmp_path, monkeypatch, data())
    intent = {"design": "compare_binary_specs", "outcome": "city", "predictors": ["private_typo", "city"]}
    body = {"request_id": "roles", "target": target(case), "intent": intent}
    manual = client.post("/research/preview", params={"project_root": str(case.project_root)}, json=body)
    agent = _execute_tool(case, "run_operation", {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
                                              "intent": intent})
    assert manual.status_code == 422 and not agent.ok
    for error in (manual.text, str(agent.error_details)):
        assert all(key in error for key in ("predictors[0]", "predictors[1]", "outcome")), (
            "Identify every affected role without asking for one repair per turn")
        assert "private_typo" not in error and "city" not in error


def test_research_mean_comparison_and_binary_specs(tmp_path, monkeypatch, client):
    frame = data(20)
    frame["choice"] = [int((i * 7) % 13 < 6) for i in range(len(frame))]
    case = design_fixture(tmp_path, monkeypatch, frame)
    for intent in ({"design": "compare_means", "outcome": "deposits", "group": "city"},
                   {"design": "compare_binary_specs", "outcome": "choice", "predictors": ["deposits"]}):
        draft = preview(case.project_root, target(case), intent, intent["design"])
        done = _confirm(client, case.project_root, draft).json()
        assert done["status"] == "completed", done["error"]
        assert all(step["artifact_refs"] for step in done["steps"])
        if intent["design"] == "compare_means":
            rows = done["research"]["results"]
            assert all(row["refs"] for row in rows)
            assert rows[2]["value"] == -1.5 and rows[3]["value"] > 0
            assert "this comparison only" in str(draft["research"]["assumptions"])


def test_first_stage_uses_the_selected_project_model(tmp_path, client):
    from tests.test_agent_completion_iv import build_products

    project, contract, _ = build_products(tmp_path / "first-stage")
    source = contract["source"]
    dataset = {"kind": "dataset_node", "run_id": source["run_id"],
               "node_id": "stage:cleaned", "artifact_id": source["artifact_id"]}
    draft = preview(project, dataset, {"design": "iv_first_stage", "model_ref": "model:iv_2sls_1"}, "stage")
    done = _confirm(client, project, draft).json()
    assert done["status"] == "completed", done["error"]
    assert done["steps"][0]["artifact_refs"]


def test_compact_form_cannot_mix_approvals_or_bypass_plan(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, data())
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": DID}
    assert not _execute_tool(case, "run_operation", {**args, "plan_step_id": "override"}).ok
    case.orchestrator.execution_mode = "auto"
    result = _execute_tool(case, "run_operation", args)
    assert result.ok and result.output["plan_required"], result
    assert not case.orchestrator.operation_store.list_records()


def test_wire_schema_covers_accepted_roles_and_binary_requires_both_levels():
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.research_intents import agent_intent_schema, compile_intent

    before = catalog()
    from workbench.research_orchestration import COMPOSE_SCHEMA

    *presets, compose = agent_intent_schema()["oneOf"]
    assert compose == COMPOSE_SCHEMA
    for design, wire in zip(before, presets, strict=True):
        schema = design["schema"]
        assert wire["required"] == schema["required"]
        assert wire["properties"].keys() == schema["properties"].keys()
        assert wire["properties"]["design"]["const"] == design["id"]
    assert before == catalog(), "Project from a private copy so the form keeps its field selectors"
    intent = {"design": "compare_binary_specs", "outcome": "x", "predictors": ["z"]}
    frame = pd.DataFrame({"x": [0., 1., None], "z": [1., 2., 3.]})
    assert compile_intent(intent, {}, frame)[0]
    for values in ([1., 1., None], [0., 1., 2.], [0., 1., float("inf")]):
        with pytest.raises(OperationValidationError, match="binary outcome"):
            compile_intent(intent, {}, frame.assign(x=values))
