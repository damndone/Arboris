"""Request evidence for estimates, first-stage diagnostics, comparisons and variable metadata."""

import asyncio
import json

import httpx
import pytest

from tests.test_agent_completion_iv import products
from tests.test_v192_agent_prefetch import REMOTE, chain, panel_seed
from tests.test_v192_agent_request_projection import tool_content, append_result, setup
from workbench.agent.compaction import CutPlan, write_summary
from workbench.agent.context import ContextBuilder
from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result
from workbench.artifacts import register_artifact, write_json
from workbench.egress import EgressPolicy, egress_project, policy_path, save_policy
from workbench.llm import client


def test_small_requested_coefficient_table_survives_compaction_and_policy_changes(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    row = {"term": "dose", "estimate": 0.125, "std_error": 0.02, "p_value": 0.0,
           "ci_lower": 0.08, "ci_upper": 0.17, "source_id": "coef.dose"}
    model = {"run_id": "seed", "model_id": "fit", "model_type": "ols", "outcome": "health",
             "covariance": "robust", "confidence_interval": {"level": 0.95, "method": "t"},
             "coefficients": [row], "missing_terms": ["baseline"],
             "coefficient_selectors": [{"term": "dose", "result_id": "coef:" + "a" * 64}],
             "evidence_ref": {"artifact_id": "fit", "run_id": "seed", "registered_sha256": "a" * 64}}
    append_result(repo, "chain", "inspect_project_model_coefficients", "lookup", {
        "models": [model], "omitted_sections": ["unused section " * 400]})

    def receipt():
        body = ask("Read the requested coefficient.")
        return json.loads(tool_content(body, "lookup"))

    item = receipt()
    assert item["result_ref"]
    assert item["output"]["models"] == [model]
    save_policy(tmp_path, EgressPolicy(providers={"nvidia": frozenset({"metadata"})}))
    redacted = json.dumps(receipt())
    assert "0.125" not in redacted and "coef:" not in redacted


@pytest.mark.parametrize("conflict", [None, "run_id", "model_id", "completion_ref", "ambiguous", "outside", "overlap", "missing", "oversize"])
def test_comparison_sources_survive_recall_before_the_next_answer(tmp_path, monkeypatch, conflict):
    from tests.test_v192_agent_request_projection import request_details
    from workbench.agent.request_details import result_reference

    repo, registry, ask = setup(tmp_path, monkeypatch)
    models = [{"run_id": run, "model_id": "fit", "coefficients": [{"term": "x", "estimate": value}],
               "evidence_ref": {"run_id": run, "model_id": "fit", "artifact_id": "file"}}
              for run, value in (("A", 0.172), ("B", -0.867), ("C", 0.312))]
    if conflict == "ambiguous":
        del models[0]["run_id"], models[0]["evidence_ref"]
    elif conflict == "completion_ref":
        models[0]["evidence_ref"][conflict] = {"run_id": "B", "artifact_id": "file"}
    elif conflict in ("run_id", "model_id"):
        models[0]["evidence_ref"][conflict] = "B"
    counts = [{"run_ids": ids, "inferential_tests_run_on_this_dataset": n}
              for ids, n in ((["A", "B"], 4), (["C"], 7))]
    if conflict == "overlap":
        counts[1]["run_ids"].append("A")
    elif conflict == "missing":
        del counts[1]
    tool = "inspect_project_model_coefficients"
    output = {"run_ids": ["B", "C"] if conflict == "outside" else ["A", "B", "C"],
              "models": models, "dataset_counts": counts, "omitted_sections": ["x" * 7000]}
    if conflict == "oversize":
        output["dataset_guidance"] = "界" * 800
    entry = append_result(repo, "chain", tool, "pair", output)
    ref = result_reference(str(repo.root.resolve()), "chain", entry.entry_id, tool, entry.payload["content"])
    for mode in ("first", "preview", "recall"):
        if mode == "recall":
            assert request_details(repo, registry, references=[ref]).ok
        body = ask("Compare across runs.", answered=mode != "first")
        reply = tool_content(body, "pair")
        if conflict == "oversize":
            if mode == "preview":
                assert "0.172" not in reply and json.loads(reply)["result_ref"] == ref
            else:
                assert json.loads(reply)["output"]["models"] == models
        elif conflict:
            assert "0.172" not in json.dumps(body) and "source" in reply.lower()
        else:
            output = json.loads(reply)["output"]
            assert output["models"] == models
            assert output["dataset_counts"] == counts
            assert output["run_ids"] == ["A", "B", "C"]
    assert "0.172" in entry.payload["content"]


@pytest.mark.parametrize("conflict", [None, "receipt", "branch", "malformed", "duplicate"])
def test_nested_comparison_evidence_checks_owners_but_preserves_legacy_rows(conflict):
    from workbench.egress import project_evidence_content

    model = {"run_id": "older", "coefficients": [{"estimate": 0.375}]}
    step = {"model_estimates": {"models": [model]}}
    if conflict == "receipt":
        model["evidence_ref"] = {"run_id": "other"}
    if conflict == "malformed":
        model["evidence_ref"] = {"completion_ref": ["other"]}
    if conflict == "branch":
        step["model_branches"] = [{"run_id": "other"}]
    if conflict == "duplicate":
        model.update(model_id="fit", artifact_id="a")
        step["model_estimates"]["models"].append({**model, "artifact_id": "b", "coefficients": [{"estimate": 0.468}]})
    packet = {"related": [step]}
    sent = project_evidence_content(json.dumps(packet), packet, policy=EgressPolicy(),
                                    locality="remote", allowed=frozenset({"model_result", "workbench_state"}))
    assert ("0.375" in sent) == (conflict is None), "Apply the same model source binding to nested evidence"


def test_optional_selectors_do_not_displace_a_bounded_coefficient_table():
    from workbench.agent.request_projection import _requested_coefficient_models

    rows = [{"term": str(i) * 250, "estimate": i} for i in range(4)]
    model = {"coefficients": rows, "coefficient_selectors": [
        {"term": row["term"], "result_id": "coef:" + "b" * 64} for row in rows]}
    assert _requested_coefficient_models({"models": [model]}) == [{"coefficients": rows}]
    assert model["coefficient_selectors"], "Keep the original receipt expandable"


def test_oversize_requested_table_stays_behind_one_expandable_reference(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    row = {"term": "dose", "estimate": 0.125, "identified": False, "note": "解释" * 350}
    append_result(repo, "chain", "inspect_project_model_coefficients", "lookup", {
        "models": [{"run_id": "seed", "model_id": "fit", "coefficients": [row]}]})
    body = ask("Read the requested coefficient.")
    receipt = json.loads(tool_content(body, "lookup"))
    assert receipt["result_ref"]
    assert receipt["output"]["models"] == [{"run_id": "seed", "model_id": "fit"}]


def test_protected_level_is_redacted_before_any_coefficient_preview(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    row = {"term": "group[T.PrivateCategory]", "estimate": 0.125}
    append_result(repo, "chain", "inspect_project_model_coefficients", "lookup", {
        "models": [{"run_id": "seed", "model_id": "fit", "coefficients": [row]}],
        "omitted_sections": ["unused " * 500]})
    save_policy(tmp_path, EgressPolicy(columns={"group": "restricted"}))
    body = ask("Read the requested coefficient.")
    content = tool_content(body, "lookup")
    assert "PrivateCategory" not in content and "[withheld]" in content


def test_http_receipt_keeps_only_approved_bounded_source_options(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    options = [{"step_id": step, "method": method, "result_ref": {
        "run_id": run, "artifact_id": artifact, "role": "diagnostic"}}
        for step, method, run, artifact in [
            ("fit-a", "method-a", "run-one", "result-one"),
            ("fit-b", "method-b", "run-two", "result-two")]]
    selection = {"operation_id": "report.compose", "parameter": "spec.result_refs", "options": options}
    wide = [{**item, "method": "測" * 200, "step_id": "期" * 200} for item in options * 4]
    for call_id, tool, executed, chosen in [
        ("approved", "run_operation", True, {**selection, "local_note": "private-note"}),
        ("pending", "run_operation", False, selection),
        ("other", "update_plan", True, selection),
        ("oversize", "run_operation", True, {**selection, "options": wide}),
    ]:
        append_result(repo, "chain", tool, call_id, {
            "executed": executed, "delivery_check": {"status": "partial", "report_source_options": chosen},
            "local_detail": "x" * 8000})
    body = ask("Compare the confirmed results.")
    receipts = {m["tool_call_id"]: json.loads(m["content"])["output"] for m in body["messages"] if m["role"] == "tool"}
    assert receipts["approved"]["delivery_check"] == {"status": "partial", "report_source_options": selection}
    for call_id in ("pending", "other", "oversize"):
        assert receipts[call_id]["delivery_check"] == {"status": "partial"}

    policy = policy_path(tmp_path)
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({"version": 1, "providers": {"remote": {"allow": ["aggregate"]}}}))
    restricted = ask("Check the approved results again.")
    receipt = next(m for m in restricted["messages"] if m.get("tool_call_id") == "approved")
    assert json.loads(receipt["content"])["egress_withheld"]
    assert "result-one" not in json.dumps(restricted)


def test_compact_transport_only_exposes_the_supported_public_reference_shape():
    from workbench.agent.report_source_options import projected_report_source_options

    checked = {"operation_id": "report.compose", "parameter": "spec.result_refs", "options": [
        {"step_id": "fit", "method": "estimate", "result_ref": {
            "run_id": "run", "artifact_id": "document", "role": "diagnostic"}}]}
    assert projected_report_source_options({**checked, "private_packet": "hidden"}) == checked
    stored = checked["options"][0]
    for ref in ({**stored["result_ref"], "hidden": "value"}, {**stored["result_ref"], "role": "primary"}):
        assert projected_report_source_options({**checked, "options": [{**stored, "result_ref": ref}]}) is None
    assert projected_report_source_options(None) is None
    assert projected_report_source_options({**checked, "options": checked["options"] * 9}) is None


def test_first_stage_coefficients_and_joint_wald_are_bounded_and_typed():
    row = {"term": "z", "role": "excluded_instrument", "estimate": 1.25, "std_error": 0.09}
    test = {"test": "wald_chi2", "reference_distribution": "chi2(1)", "df": 1,
            "statistic": 192.9, "p_value": 0.0, "status": "available"}
    result = {"contract": "iv-first-stage.evidence.v1", "nobs": 1500, "covariance": "HC0",
              "strength_certified": False, "equations": [
                  {"dependent": "schooling", "coefficients": [{**row, "raw_rows": ["PRIVATE"]}] * 150,
                   "excluded_instruments_test": {**test, "data": "PRIVATE"}}] * 100}
    view, omitted = _public_operation_artifact_result("post_estimation", {"result": result})
    eq = view["equations"][0]
    assert eq["coefficients"][0] == row
    assert eq["excluded_instruments_test"] == test
    assert len(eq["coefficients"]) + eq["coefficients_omitted"] == 150
    assert len(view["equations"]) + view["equations_omitted"] == 100
    assert not view["strength_certified"] and "raw_rows" in omitted
    assert "PRIVATE" not in json.dumps(view) and len(json.dumps(view)) < 7500


def test_first_stage_receipt_keeps_unavailable_wald_and_follows_egress(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    result = {"contract": "iv-first-stage.evidence.v1", "strength_certified": False,
              "equations": [{"dependent": "schooling", "coefficients": [
                  {"term": "z", "role": "excluded_instrument", "estimate": 1.25, "std_error": 0.0}],
                  "excluded_instruments_test": {"test": "wald_chi2", "reference_distribution": "chi2(1)",
                                                "df": 1, "statistic": None, "p_value": None, "status": "unavailable"}}]}
    view, omitted = _public_operation_artifact_result("post_estimation", {"result": result})
    append_result(repo, "chain", "inspect_operation_artifact", "table", {
        "artifact_evidence": {"available": True, "result": view, "evidence_ref": {"artifact_id": "table"}},
        "omitted_sections": omitted, "detail": "long" * 1900})

    def read():
        return tool_content(ask("Read the table."), "table")

    equation, = json.loads(read())["output"]["artifact_evidence"]["result"]["equations"]
    assert equation["excluded_instruments_test"] == result["equations"][0]["excluded_instruments_test"]
    assert equation["coefficients"][0]["estimate"] == 1.25
    save_policy(tmp_path, EgressPolicy(providers={"nvidia": frozenset({"metadata"})}))
    assert "1.25" not in read()

def test_completed_robust_iv_discovers_only_registered_table_workflow(products, monkeypatch):
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest, NodeOperationContextProvider
    from workbench.agent import workflow_contracts

    project, contract, evidence = products
    run = contract["source"]["run_id"]
    model = evidence["models"][0]["artifact_id"]
    request = InspectProjectModelCoefficientsRequest(run_ids=(run,), terms=("education",))
    provider = NodeOperationContextProvider(project)

    def read():
        return provider.inspect_project_model_coefficients(request)["models"][0]["iv_diagnostics"]

    assert read()["first_stage_table_request"]["step"] == {
        "operation_id": "iv.first_stage", "spec": {"model_ref": model, "model_run_id": run}}
    others = dict(workflow_contracts.WORKFLOW_STEP_SPEC_CONTRACTS)
    others.pop("iv.first_stage")
    monkeypatch.setattr(workflow_contracts, "WORKFLOW_STEP_SPEC_CONTRACTS", others)
    assert "first_stage_table_request" not in read()


def test_paired_saved_fit_receipt_keeps_both_sample_sizes(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    ask("Compare education in the two saved models.")
    models = [dict(run_id=f"r-{family}", model_id=family, model_type=family, nobs=1500,
                   coefficients=[dict(term="education", estimate=effect)],
                   evidence_ref={"run_id": f"r-{family}", "artifact_id": family})
              for family, effect in (("ols", 0.141), ("iv_2sls", 0.090))]
    append_result(repo, "chain", "inspect_project_model_coefficients", "fits", {
        "models": models, "omitted_sections": ["excluded" * 1000]})
    receipt = tool_content(ask("Read the pair."), "fits")
    assert json.loads(receipt)["output"]["models"] == models


def test_iv_second_stage_covariance_has_its_own_model_source(tmp_path):
    import hashlib
    from tests.test_v192_agent_request_iv_diagnostics import selected_iv
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest, NodeOperationContextProvider
    project = tmp_path / "analysis"
    selected_iv(project)
    run = project / "runs/run-a"
    path = run / "kernel.json"
    index = run / "artifacts_index.json"
    path.write_text(json.dumps({"contract": "workbench.inference_kernel.v1", "model_type": "iv_2sls",
                                "model_id": "ols_1", "covariance_estimator": "robust", "reference_distribution": "z"}))
    artifact = {"artifact_type": "inference_kernel", "artifact_id": "inference_kernel_ols_1",
                "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "inputs": ["ols_1"]}
    records = json.loads(index.read_bytes())
    records["artifacts"].append(artifact)
    index.write_text(json.dumps(records))
    def lookup():
        request = InspectProjectModelCoefficientsRequest(run_ids=("run-a",), terms=("x1",))
        return NodeOperationContextProvider(project).inspect_project_model_coefficients(request)["models"][0]
    model = lookup()
    kernel = model["coefficient_inference"]
    assert kernel["covariance_estimator"] == "robust" and kernel["reference_distribution"] == "z"
    assert kernel["source"]["sha256"] == artifact["sha256"]
    assert model["iv_diagnostics"]["weak_instruments"]["reference_distribution"] == "chi2(1)"
    path.write_text(path.read_text() + " ")
    assert "coefficient_inference" not in lookup()


def test_cross_run_reads_overlap_preserve_order_and_reject_unknown_run_before_reading(tmp_path, monkeypatch):
    from contextvars import ContextVar
    from threading import Barrier, get_ident

    import pytest
    from tests.test_agent_context_tools import _write_project_run
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest, NodeOperationContextProvider
    from workbench.agent.context_tools_support import model_tools
    from workbench.agent.tools import ToolVisibleError

    for name in ("second", "first"):
        _write_project_run(tmp_path, run_id=name)
    provider = NodeOperationContextProvider(tmp_path)
    seen = {}
    owner = ContextVar("test_owner")
    owner.set("current-project")
    barrier = Barrier(2, timeout=1)
    read = model_tools.read_model_results

    def observe(path):
        seen[path.name] = (get_ident(), owner.get())
        barrier.wait()
        return read(path)

    monkeypatch.setattr(model_tools, "read_model_results", observe)

    def lookup(*runs):
        return provider.inspect_project_model_coefficients(
            InspectProjectModelCoefficientsRequest(run_ids=runs, terms=("x1",)))["models"]

    with pytest.raises(ToolVisibleError, match="PROJECT_RUN_NOT_FOUND"):
        lookup("second", "unavailable")
    assert not seen
    rows = lookup("second", "first")
    assert [row["run_id"] for row in rows] == ["second", "first"]
    assert {session for _, session in seen.values()} == {"current-project"}
    assert len({thread for thread, _ in seen.values()}) == 2

    def broken(path):
        if path.name == "first":
            raise ValueError("unreadable model")
        return read(path)

    monkeypatch.setattr(model_tools, "read_model_results", broken)
    with pytest.raises(ValueError, match="unreadable model"):
        lookup("second", "first")


@pytest.mark.parametrize("restriction", ["column", "provider"])
def test_local_dictionary_prompt_stays_in_project_history(panel_seed, monkeypatch, restriction):
    provider, run = panel_seed
    private = "quarter"
    diagnostic = run / "diagnostic_summary.json"
    write_json(diagnostic, {"schema_version": "diagnostic_summary.v1", "run_id": run.name,
                            "labels": {"variable_labels": {}, "value_labels": {}}})
    register_artifact(run, "diagnostic_summary", diagnostic, "metadata", "diagnostics", [])
    _, core, _ = chain(panel_seed, monkeypatch)
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"Recorded."},"finish_reason":"stop"}]}\n\n')

    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(respond)))
    with egress_project(provider.project_root):
        answer = asyncio.run(core.prompt("如果剂量降低 2 毫克，缓解的概率会提高多少？"))
        assert not requests and private in answer
        policy = (EgressPolicy(columns={private: "restricted"}) if restriction == "column" else
                  EgressPolicy(providers={REMOTE.provider_id: frozenset({"workbench_state"})}))
        save_policy(provider.project_root, policy)
        reply = "Please explain sampling uncertainty."
        asyncio.run(core.prompt(reply))
        [body] = requests
        assistant, = [m for m in body["messages"] if m.get("role") == "assistant"]
        assert assistant == {"role": "assistant", "content": "Workbench asked the user to clarify the data definitions locally."}
        assert any(m["role"] == "user" and m["content"] == reply for m in body["messages"])
        entries = core.repository.get_branch(core.session_id)
        original, = [e for e in entries if "early_probability_question" in e.payload]
        assert original.payload["content"] == answer and private in original.payload["early_probability_question"]["columns"]
        snapshot = ContextBuilder(core.repository).build(core.session_id)
        assert snapshot.messages[snapshot.source_entry_ids.index(original.entry_id)] == assistant
        assert any(m["role"] == "assistant" and m["content"].startswith("Recorded.")
                   for m in snapshot.messages)
        plan = CutPlan((original,), None, None, True)
        asyncio.run(write_summary(core.adapter, plan))
        summary_request = json.dumps(requests[1], ensure_ascii=False)
        assert assistant["content"] in summary_request and private not in summary_request
        assert "early_probability_question" not in json.dumps(requests)


def test_first_stage_view_names_the_inference_policy_only_when_the_result_recorded_one():
    saved = {"contract": "iv-first-stage.evidence.v1", "nobs": 1500, "covariance": "HC0", "equations": []}
    earlier, _ = _public_operation_artifact_result("post_estimation", {"result": saved})
    later, _ = _public_operation_artifact_result(
        "post_estimation", {"result": {**saved, "inference_policy_version": "v3"}})
    assert "inference_policy_version" not in earlier
    assert later == {**earlier, "inference_policy_version": "v3"}
