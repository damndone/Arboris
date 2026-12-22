"""Local discovery and single-source previews share the public research contracts."""

from io import BytesIO
import json
import subprocess
import sys

import pytest

from tests.test_manual_operations import client
from tests.test_research_intents import data, design_fixture
from workbench.mcp_client import connect
from workbench.mcp_server import LINE_LIMIT, ResearchServer, write_message
from workbench.research_intents import catalog, lookup


CAPABILITY = "statistical.explore"
BINDINGS = {"operation": "summarize", "selected_columns": ["deposits"], "options": {}}


def compose(**changes):
    return {"design": "compose", "goals": [{"capability": CAPABILITY, "bindings": {**BINDINGS, **changes}}]}


def test_discover_static_pages_and_request_one_schema_without_reading_data(tmp_path):
    root = str(tmp_path)
    with connect(root, "unavailable", "stage:source", "unavailable") as client:
        tools = {tool["name"]: tool["inputSchema"] for tool in client.list_tools()}
        assert {"arboris_preview_" + item["id"] for item in catalog()} <= tools.keys()
        assert {"arboris_capabilities", "arboris_preview_compose", "arboris_status"} <= tools.keys()
        assert CAPABILITY not in json.dumps(tools), "Send the binding schema only on demand"
        page = client.capabilities()
        assert len(page["items"]) == 20 < page["total"]
        following = client.capabilities(offset=20)
        assert {item["id"] for item in page["items"]}.isdisjoint(item["id"] for item in following["items"])
        assert all("schema" not in item for item in page["items"])
        assert client.capabilities(offset=page["total"])["items"] == []
        assert CAPABILITY in {item["id"] for item in client.capabilities(query=CAPABILITY)["items"]}
        detail, = client.capabilities(capability=CAPABILITY)["items"]
        assert detail["id"] == CAPABILITY and detail["route"] == "workflow"
        assert detail["summary"] and detail["schema"]
        assert root not in json.dumps(detail)
        separate, = client.capabilities(capability="code.execute")["items"]
        assert separate["route"] == "dedicated" and separate["reason"] and "schema" not in separate
        from concurrent.futures import ThreadPoolExecutor

        queries = [CAPABILITY, "code.execute"] * 8
        with ThreadPoolExecutor(4) as threads:
            observed = threads.map(lambda key: client.capabilities(capability=key)["items"][0]["id"], queries)
            assert list(observed) == queries, "Keep each response with the request that acquired the stream"
        for args in ({"offset": -1}, {"offset": True}, {"query": []}, {"project_root": root}):
            reply = client.call_tool("arboris_capabilities", args)
            assert reply["isError"] and root not in json.dumps(reply)


def test_compose_uses_the_real_local_review_and_keeps_status_connection_scoped(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, data())
    root = str(case.project_root)
    scope = (root, case.run_id, "stage:source", case.artifact_id)
    with connect(*scope) as client:
        invalid = client.call_tool("arboris_preview_compose", compose(selected_columns=["private_missing"]))
        assert invalid["isError"] and "private_missing" not in json.dumps(invalid)
        assert "bindings" in invalid["content"][0]["text"]
        response = client.call_tool("arboris_preview_compose", compose(), next_actions=True)
        assert not response["isError"], response
        draft = response["structuredContent"]
        assert draft["status"] == "awaiting_confirmation" and draft["next_actions"] == ["review_in_workbench"]
        assert set(draft) == {"request_id", "status", "steps", "review", "next_actions"}
        assert "Add step > Research > Review MCP preview" in draft["review"]
        assert len(draft["steps"]) == 1 and draft["steps"][0]["operation_id"] == CAPABILITY
        assert set(draft["steps"][0]) == {"step_id", "operation_id"}
        ref = {"request_id": draft["request_id"]}
        review = lookup(root, draft["request_id"])
        assert review["confirmation_required"] and not review["operation_record_id"]
        assert review["steps"][0]["spec"]["selected_columns"] == ["deposits"]
        status = client.call_tool("arboris_status", ref)
        assert status["structuredContent"] == {key: draft[key] for key in ("request_id", "steps", "status")}
        for secret in (root, "deposits", review["fingerprint"], review["preview_id"]):
            assert secret not in json.dumps([response, status])
        for name in ("arboris_confirm", "arboris_execute"):
            with pytest.raises(RuntimeError, match="Unknown tool"):
                client.call_tool(name, ref)
    with connect(*scope) as other:
        assert other.call_tool("arboris_status", ref)["isError"]
    assert not case.orchestrator.operation_store.list_records()


def test_reject_other_sources_before_creating_a_preview(tmp_path):
    attempted = []
    call = ResearchServer(tmp_path, {}, catalog, lambda *args: attempted.append(args), None).connection()
    for intent in (compose(source={"run_id": "private"}), compose(model_run_id="private"),
                   compose(options={"nested": [{"run_id": "private"}]}),
                   compose(options={"bindings": {"input_path": "private"}}),
                   {"design": "compose", "goals": [{"capability": "code.execute", "bindings": {}}]},
                   dict(compose(), mode="confirm"), dict(compose(), target={"run_id": "private"})):
        response = call({"name": "arboris_preview_compose", "arguments": intent})
        assert response["result"]["isError"] and "private" not in json.dumps(response)
    assert not attempted, "Verify single-source bindings before handing an intent to local preview"


@pytest.mark.parametrize("bad", [b'{"design":"a","\\u0064esign":"b"}', b'{"design":"bad","nested":NaN}',
                                 None], ids=["duplicate", "nonfinite", "oversize"])
def test_mcp_cli_refuses_ambiguous_or_oversized_input_before_connecting(tmp_path, monkeypatch, bad):
    from io import TextIOWrapper
    from workbench import mcp_client

    monkeypatch.setattr(sys, "argv", ["mcp", "--project-root", str(tmp_path), "--run-id", "r",
                                     "--node-id", "stage:source", "--artifact-id", "d", "preview"])
    if bad is None:
        bad = b'{"design":"bad","nested":"' + b"x" * LINE_LIMIT + b'"}'
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(bad)))
    monkeypatch.setattr(mcp_client, "connect", lambda *_: pytest.fail("Validate stdin before connecting"))
    with pytest.raises(SystemExit) as caught:
        mcp_client.main()
    assert caught.value.code == 2


def test_cli_discovers_a_binding_contract(tmp_path):
    result = subprocess.run([sys.executable, "-P", "-m", "workbench.mcp_client", "--project-root", str(tmp_path),
                             "--run-id", "r", "--node-id", "stage:source", "--artifact-id", "a",
                             "capabilities", "--capability", CAPABILITY], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    item, = json.loads(result.stdout)["items"]
    assert item["id"] == CAPABILITY and item["schema"]


def test_refuse_oversize_messages_before_writing_a_partial_frame():
    output = BytesIO()
    with pytest.raises(ValueError, match="1 MiB"):
        write_message(output, {"query": "x" * LINE_LIMIT})
    assert not output.getvalue()


def test_oversized_response_id_does_not_end_the_connection(tmp_path):
    server = ResearchServer(tmp_path, {}, catalog, None, None)
    request = {"jsonrpc": "2.0", "method": "tools/list", "id": "x" * (LINE_LIMIT - 60)}
    lines = BytesIO()
    write_message(lines, request)
    write_message(lines, {"jsonrpc": "2.0", "method": "ping", "id": 2})
    lines.seek(0)
    output = BytesIO()
    server.serve(lines, output)
    refused, pong = map(json.loads, output.getvalue().splitlines())
    assert "error" in refused and pong["result"] == {}


@pytest.mark.parametrize("design", [item["id"] for item in catalog()] + ["compose"])
def test_all_research_adapters_bind_identical_reviewed_graphs(tmp_path, monkeypatch, client, design):
    from pathlib import Path

    from tests.test_agent_completion_iv import build_products
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_cli_analyze import confirm, invoke
    from tests.test_read_only_analysis import _Fixture
    from tests.test_research_intents import DID, target
    from tests.test_research_synthetic_assignment import ROLES, panel
    from tests.test_research_treatment import INTENT, sample
    from workbench.agent.proposals import ProposalStore
    from workbench.projects import create_project

    frame = data(20)
    frame["choice"] = [int((i * 7) % 13 < 6) for i in range(len(frame))]
    if design == "iv_first_stage":
        root, contract, _ = build_products(tmp_path / "iv")
        source = contract["source"]
        dataset = {"kind": "dataset_node", "run_id": source["run_id"], "node_id": "stage:cleaned",
                   "artifact_id": source["artifact_id"]}
        case = _Fixture(tmp_path, source=(root, source["run_id"], source["artifact_id"]))
        intent = {"design": design, "model_ref": "model:iv_2sls_1"}
    else:
        intent = {DID["design"]: DID, "compare_means": {"design": design, "outcome": "deposits", "group": "city"},
                  "compare_binary_specs": {"design": design, "outcome": "choice", "predictors": ["deposits"]},
                  INTENT["design"]: INTENT, ROLES["design"]: ROLES, "compose": compose()}[design]
        case = design_fixture(tmp_path, monkeypatch, {
            INTENT["design"]: sample, ROLES["design"]: panel}.get(design, lambda: frame)())
        root, dataset = case.project_root, target(case)
        create_project(root.parent, root.name)
    run, node, artifact = (dataset[key] for key in ("run_id", "node_id", "artifact_id"))
    body = {"target": dataset, "request_id": "manual", "intent": intent}
    ui = client.post("/research/preview", params={"project_root": str(root)}, json=body)
    assert ui.status_code == 200, ui.text
    manual = ui.json()
    args = ("analyze", "research", root, "--run", run, "--node", node, "--artifact", artifact, "--intent")
    path = tmp_path / "design.json"
    path.write_text(json.dumps(intent), encoding="utf-8")
    cli = invoke(*args, "@" + str(path))
    assert cli.exit_code == 0, cli.output
    local = json.loads(cli.stdout)
    assert json.loads(invoke(*args, json.dumps(intent)).stdout) == local
    assert confirm(root, manual).exit_code != 0
    with connect(str(root), run, node, artifact) as remote:
        reply = remote.call_tool("arboris_preview_" + design, intent)
        assert not reply["isError"], reply
        assert "fingerprint" not in reply["structuredContent"]
        review = lookup(root, reply["structuredContent"]["request_id"])
    store = ProposalStore(Path(root) / "workbench", create=False)
    proposals = []
    for draft in (manual, local, review):
        assert draft["status"] == "awaiting_confirmation" and draft["operation_record_id"] is None
        assert draft["research"] == manual["research"] and draft["steps"] == manual["steps"]
        saved = store.latest_revision(draft["preview_id"])
        proposals.append((saved.changes, saved.preconditions["design_column_types"]))
    case.orchestrator.execution_policy = "proposal_only"
    result = _execute_tool(case, "run_operation", {"source": {"run_id": run, "node_ref": node}, "intent": intent})
    assert result.ok and result.output["requires_confirmation"], result
    bound = result.output["proposal"]
    assert not case.orchestrator.operation_store.list_records()
    assert bound["preconditions"]["research"] == manual["research"]
    assert manual["research"]["input_checks"]
    assert proposals == [(bound["changes"], bound["preconditions"]["design_column_types"])] * 3
    if design == "compare_binary_specs":
        from workbench.http.runs_routes import router

        client.app.include_router(router)
        done = confirm(root, local)
        assert done.exit_code == 0, done.output
        finished = json.loads(done.stdout)
        assert finished["status"] == "completed" and all(s["artifact_refs"] for s in finished["steps"])
        assert json.loads(confirm(root, local).stdout) == finished
        primary, alternative, margins, report = finished["steps"]
        assert primary["display_name"] != alternative["display_name"]
        for fit in (primary, alternative):
            assert len([node for node in fit["node_refs"] if node.get("model")]) == 1
        assert "deposits" in manual["expected_effect"][2]
        assert margins["display_name"] == "Marginal effects"
        files = {ref["report_format"]: ref["artifact_id"] for ref in report["artifact_refs"] if "report_format" in ref}
        assert files.keys() == {"html", "pdf", "xlsx"}, "Offer only the registered renderings of this collection"
        endpoint = f"/runs/{run}/artifacts/{files['html']}"
        params = {"project_root": str(root), "view": "local"}
        preview = client.get(endpoint, params=params)
        assert preview.status_code == 200, preview.text[:120]
        assert "sandbox" in preview.headers["Content-Security-Policy"]
        directory = Path(root) / "runs" / run
        index = json.loads((directory / "artifacts_index.json").read_bytes())
        path = directory / next(row["path"] for row in index["artifacts"] if row["artifact_id"] == files["html"])
        assert preview.content == path.read_bytes()
        from workbench.artifacts import artifact_index_transaction, sha256_file

        for fmt in ("pdf", "xlsx", "report_collection"):
            with artifact_index_transaction(directory) as entries:
                item = next(row for row in entries["artifacts"] if
                            (row["artifact_type"] == fmt if fmt == "report_collection" else row["artifact_id"] == files[fmt]))
                target = directory / item["path"]
                original, digest = target.read_bytes(), item["sha256"]
                target.write_bytes(original + b" ")
                if fmt != "xlsx":
                    item["sha256"] = sha256_file(target)
            assert confirm(root, local).exit_code != 0, f"Reject changed {fmt} even on a completed operation"
            with artifact_index_transaction(directory) as entries:
                target.write_bytes(original)
                next(row for row in entries["artifacts"] if row["artifact_id"] == item["artifact_id"])["sha256"] = digest
        assert json.loads(confirm(root, local).stdout) == finished
        path.write_bytes(b"<html>replaced</html>")
        assert confirm(root, local).exit_code != 0, "Never reuse a report whose HTML changed"
        assert client.get(endpoint, params=params).status_code == 409, "Check the HTML digest before returning preview bytes"


@pytest.mark.parametrize("bad", ['{"design":"a","design":"compare_means","outcome":"deposits","group":"city"}',
                                 '["compare_means"]', '{"design":"compose","goals":[NaN]}'])
def test_research_cli_refuses_ambiguous_documents(tmp_path, monkeypatch, bad):
    from tests.test_cli_analyze import invoke

    case = design_fixture(tmp_path, monkeypatch, data())
    result = invoke("analyze", "research", case.project_root, "--run", case.run_id, "--node", "stage:source",
                    "--artifact", case.artifact_id, "--intent", bad)
    assert result.exit_code != 0 and "--intent" in result.output and "JSON" in result.output, result.output


def test_project_denial_applies_to_every_research_adapter_before_review_or_confirmation(tmp_path, monkeypatch, client):
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_cli_analyze import confirm, invoke
    from tests.test_manual_operations import _confirm
    from tests.test_research_intents import target
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.projects import create_project

    case = design_fixture(tmp_path, monkeypatch, data())
    root = case.project_root
    create_project(root.parent, root.name)
    intent = {"design": "compare_means", "outcome": "deposits", "group": "city"}
    params = {"project_root": str(root)}
    body = {"request_id": "pending", "target": target(case), "intent": intent}
    ui = client.post("/research/preview", params=params, json=body).json()
    scope = (str(root), case.run_id, "stage:source", case.artifact_id)
    args = ("analyze", "research", root, "--run", scope[1], "--node", scope[2], "--artifact", scope[3],
            "--intent", json.dumps(intent))
    local = json.loads(invoke(*args).stdout)
    save_project_permission_settings(root, expected_revision=MISSING_PERMISSIONS_REVISION,
        payload={"deny": [{"class": "analyze", "operation_id": "test.t_tests"}]})
    denied = client.post("/research/preview", params=params, json=dict(body, request_id="denied"))
    assert denied.status_code == 403, "Apply project denials before preparing any research draft"
    assert _confirm(client, root, ui).status_code == 403
    assert "OPERATION_DENIED" in invoke(*args, "--request-id", "cli-denied").output
    assert "OPERATION_DENIED" in confirm(root, local).output
    with connect(*scope) as remote:
        reply = remote.call_tool("arboris_preview_compare_means", intent)
        assert reply["isError"] and str(root) not in json.dumps(reply)
        assert "permission" in reply["content"][0]["text"]
    refused = _execute_tool(case, "run_operation", {"intent": intent, "source": {"run_id": scope[1], "node_ref": scope[2]}})
    assert not refused.ok and not case.orchestrator.operation_store.list_records()
    assert client.get("/research/preview", params=dict(params, request_id="denied")).status_code == 404


@pytest.mark.parametrize("design", ["compare_means", "treatment_effect"])
def test_required_sample_checks_survive_bounded_plan_checks(tmp_path, monkeypatch, design):
    from tests.test_research_treatment import INTENT, sample
    from workbench import research_contracts
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.research_intents import compile_intent

    frame = sample()
    monkeypatch.setattr(research_contracts, "SOURCE_CHECK_CELLS", 1)
    intent = INTENT if design == INTENT["design"] else {"design": design, "outcome": "score", "group": "arm"}
    result = compile_intent(intent, {}, frame)
    assert result.research["input_checks"][0]["status"] == "passed"
    with pytest.raises(OperationValidationError):
        compile_intent(intent, {}, frame.assign(arm=1))
