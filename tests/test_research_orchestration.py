"""Research goals share the registered operation contracts across surfaces."""
import json

from jsonschema import Draft202012Validator
import pytest

from tests.workflow_fixtures import model_branch, workflow_step
from tests.test_manual_operations import _confirm, client
from tests.test_native_prediction_apply_workflow import project as forest_project
from tests.test_research_intents import data, design_fixture, target
from workbench.agent.capability_contract import capability_inventory
from workbench.agent.operations import OperationRegistry
from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS, validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError
from workbench.http.operation_routes import _DEDICATED
from workbench.research_intents import compile_intent
from workbench.agent.workflow_contract_parts.validation import validate_model_genesis_spec
from workbench.research_orchestration import capability_page, family_step, family_steps


def goal(name, **fields):
    return {"capability": name, "bindings": fields}


def compose(*goals):
    return {"design": "compose", "goals": list(goals)}


def test_repeated_measures_schema_and_genesis_share_the_fitting_contract():
    entry, = capability_page(capability="model.linear_mixed_effects")["items"]
    schema = Draft202012Validator(entry["schema"]["properties"]["model_options"])
    options = dict(subject_id="unit", time="visit", group="arm", fit_method="ml", random_slope=False)
    spec = dict(model_family="linear_mixed_effects",
                branches=[dict(branch_id="b1", outcome="y", predictors=["x"])])
    schema.validate(options)
    validate_model_genesis_spec(dict(spec, model_options=options))
    for key, bad in (("fit_method", "ML"), ("random_slope", 0)):
        for invalid in ({k: v for k, v in options.items() if k != key}, {**options, key: bad}):
            with pytest.raises(OperationValidationError, match=key):
                validate_model_genesis_spec(dict(spec, model_options=invalid))
            assert not schema.is_valid(invalid), "Expose the same required values before submission"


def test_genesis_covariance_choices_match_the_available_bindings():
    for family, cluster_allowed in (("ols", True), ("panel_ols", True), ("iv_2sls", False), ("did", True)):
        entry, = capability_page(capability="model." + family)["items"]
        covariance = Draft202012Validator(entry["schema"]["properties"]["covariance"])
        assert covariance.is_valid("clustered") == cluster_allowed
        assert covariance.is_valid("robust")
    branch = dict(branch_id="b1", outcome="y", predictors=["x"], covariance="clustered")
    with pytest.raises(OperationValidationError, match=r"model_options\.cluster"):
        validate_model_genesis_spec(dict(model_family="ols", branches=[branch]))
    validate_model_genesis_spec(dict(model_family="ols", model_options={"cluster": "school"}, branches=[branch]))
    with pytest.raises(OperationValidationError, match="applies only to covariance clustered"):
        validate_model_genesis_spec(dict(model_family="ols", model_options={"cluster": "school"},
                                         branches=[dict(branch, covariance="robust")]))
    unset = {key: value for key, value in branch.items() if key != "covariance"}
    with pytest.raises(OperationValidationError, match="covariance is not set; set covariance clustered"):
        validate_model_genesis_spec(dict(model_family="ols", model_options={"cluster": "school"}, branches=[unset]))


@pytest.mark.parametrize("step_options, branch_options, refused", [
    (None, {"cluster": "school"}, True),
    ({"cluster": "school"}, {"cluster": "class"}, True),
    ({"cluster": "school"}, {"cluster": "school"}, False),
    ({"cluster": "school"}, {}, False),
])
def test_a_branch_model_option_the_step_does_not_give_is_refused_not_ignored(step_options, branch_options, refused):
    """Replay of dev18 cluster_rct on 375ebe71f: a cluster column inside the branch was accepted and never
    fitted, because the fit reads model_options from the step."""
    branch = dict(branch_id="b1", outcome="y", predictors=["x"], covariance="clustered", model_options=branch_options)
    spec = dict(model_family="ols", branches=[branch], **({"model_options": step_options} if step_options else {}))
    if refused:
        with pytest.raises(OperationValidationError, match="sets model_options, which apply to the whole"):
            validate_model_genesis_spec(spec)
    else:
        validate_model_genesis_spec(spec)


def test_iv_requires_a_real_cluster_binding_before_a_run_exists(tmp_path):
    from workbench.agent.contract_help import help_for
    from workbench.orchestrator import run_workflow
    from workbench.services.run_service import _submit_run

    branch = dict(branch_id="b", outcome="y", predictors=["x"])
    spec = dict(model_family="iv_2sls", iv_endog=["d"], iv_instruments=["z"], branches=[branch])
    validate_model_genesis_spec(dict(spec, covariance="robust"))
    for target in (spec, branch):
        target["covariance"] = "clustered"
        with pytest.raises(OperationValidationError, match="cannot bind clustered") as error:
            validate_model_genesis_spec(spec)
        assert "model.rerun" not in str(error.value) + help_for(str(error.value))
        del target["covariance"]
    args = dict(model_type="iv_2sls", covariance="clustered", mode="auto", y="y", x=["x"])
    with pytest.raises(ValueError, match="cluster column"):
        run_workflow(tmp_path, [], **args)
    with pytest.raises(ValueError, match="cluster column"):
        _submit_run(tmp_path, form=args, upload_bytes=b"y,x,d,z", upload_filename="test.csv", started_at="")
    assert not (tmp_path / "runs").exists()


def test_every_active_capability_has_one_route_and_fetches_only_its_own_schema(client):
    expected = ({c.capability_id for c in capability_inventory()} | set(OperationRegistry().operation_ids())
                | {r[0] for r in _DEDICATED} | set(WORKFLOW_STEP_SPEC_CONTRACTS))
    received = {}
    for offset in range(0, len(expected), 20):
        page = client.get("/research/capabilities", params={"offset": offset}).json()
        assert page["total"] == len(expected) and 0 < len(page["items"]) <= 20
        assert not any("schema" in i for i in page["items"])
        received.update({i["id"]: i["route"] for i in page["items"]})
    assert set(received) == expected
    for name, route in received.items():
        entry, = capability_page(capability=name)["items"]
        assert entry["id"] == name
        if route in {"model", "workflow"}:
            Draft202012Validator.check_schema(entry["schema"])
            assert entry["requirements"]["input_check"] != "deferred", f"Declare a real input check for {name}"
            assert {"input_check", "permission", "confirmation", "consumes_frame"} <= entry["requirements"].keys()
        else:
            assert entry["reason"] and "schema" not in entry
    assert received["model.custom"] == received["code.execute"] == received["external.query"] == "dedicated"
    assert received["model.ols"] == "model" and received["test.proportions"] == "workflow"


def test_explicit_model_roles_bind_a_declared_consumer_without_a_handwritten_dag():
    import pandas as pd
    frame = pd.DataFrame({"value": list(range(30)), "size": list(range(30))})
    model = goal("model.ols", outcome="value", predictors=["size"])
    diagnostic = goal("model.white_test")
    steps, report, types = compile_intent(compose(model, diagnostic), {}, frame)
    assert list(s["operation_id"] for s in steps) == ["model.genesis", "model.white_test"]
    assert steps[1]["depends_on"] == [steps[0]["step_id"]]
    assert steps[1]["spec"]["branch_id"] == steps[0]["spec"]["branches"][0]["branch_id"]
    assert set(types) == {"value", "size"} and "deferred" in str(report["assumptions"]).lower()
    assert report["input_checks"][1]["code"] == "UPSTREAM_SOURCE_PENDING", (
        "Name the missing upstream fit in the preview instead of implying this diagnostic has no validator."
    )
    for invalid in (compose(diagnostic), compose(model, model, diagnostic), compose(dict(model, **{"from": [1]})),
                    compose(goal("code.execute")), compose(goal("unknown.operation")),
                    compose(goal("model.ols", outcome="absent", predictors=["size"]))):
        with pytest.raises(OperationValidationError):
            compile_intent(invalid, {}, frame)


def test_all_pack_examples_compile_through_the_same_named_roles():
    import pandas as pd
    from tests.test_p7_adoption_calls import _cases
    from workbench.agent.p7_pack_registry import p7_pack_registry

    examples = _cases()
    for name in p7_pack_registry.operation_ids():
        frame, request = examples[name]
        options = {k: v for k, v in request["options"].items() if v is not None}
        fields = dict(request["column_bindings"], options=options)
        if len(WORKFLOW_STEP_SPEC_CONTRACTS[name].field_enums.get("input_mode", ())) != 1:
            fields["input_mode"] = request["input_mode"]
        steps, summary, _ = compile_intent(compose(goal(name, **fields)), {},
                                           frame if frame is not None else pd.DataFrame())
        assert steps[0]["operation_id"] == name
        assert steps[0]["spec"]["column_bindings"] == request["column_bindings"]
        assert len(summary["assumptions"]) == 1


def test_data_operation_examples_and_column_roles_come_from_their_declarations():
    from workbench.data_operation_registry import data_operation_declarations
    for entry in data_operation_declarations():
        request = compose(goal(entry.workflow_operation_id, **entry.example))
        steps, report, _ = compile_intent(request, {}, entry.example_frame())
        [check] = report["input_checks"]
        if entry.secondary_input:
            assert check["code"] == "SECONDARY_SOURCE_PENDING"
            entry.check_input(entry.example_frame(), entry.parameters_of(entry.example), entry.example_secondary_frame())
        else:
            assert check["status"] == "passed", (entry.operation, check)
        assert steps[0]["operation_id"] == entry.workflow_operation_id
    iv, = capability_page(capability="model.iv_2sls")["items"]
    for field in ("iv_endog", "iv_instruments"):
        assert field in iv["schema"]["required"] and iv["schema"]["properties"][field]["items"]["x-column"]
    did, = capability_page(capability="model.did")["items"]
    validator = Draft202012Validator(did["schema"])
    base = dict(outcome="measure", predictors=[], entity_col="unit", time_col="period", did_mode="two_by_two")
    assert not validator.is_valid(dict(base, did_cohort_col="start"))
    assert validator.is_valid(dict(base, did_treat_col="arm", did_post_col="after"))


def test_input_checks_reject_incompatible_direct_and_composed_bindings():
    import pandas as pd
    from workbench.agent.workflow_contracts import validate_workflow_steps

    frame = pd.DataFrame(dict(y=[0, 1, 1, 0], x=[1, 2, 3, 4]))
    model = dict(step_id="fit", operation_id="model.genesis", spec=dict(
        model_family="logit", branches=[dict(branch_id="b", outcome="y", predictors=["x"])]))
    diagnostic = dict(step_id="check", operation_id="model.white_test", depends_on=["fit"], spec={"branch_id": "b"})
    with pytest.raises(OperationValidationError, match="incompatible"):
        validate_workflow_steps([model, diagnostic], available_columns=list(frame))
    for bad in [goal("data.rename", mapping={"x": "y"}), goal("data.row_index", output="x"),
                goal("data.lag", columns=["x"], lags=[1])]:
        with pytest.raises(OperationValidationError, match="collide|already exists"):
            compile_intent(compose(bad), {}, frame.assign(x_lag1=frame.x))
    with pytest.raises(OperationValidationError, match="required_steps"):
        compile_intent(compose(goal("report.compose", required_steps=["absent"])), {}, frame)


def test_adapter_limits_and_data_types_precede_approval_without_rebuilding_the_registry(monkeypatch):
    import pandas as pd
    from workbench.agent import workflow_capability_registry
    frame = pd.DataFrame({"x": range(8), "y": range(8), "name": list("abcdefgh")})
    adapter = "prediction.prediction_ridge"
    declared, = capability_page(capability=adapter)["items"]
    limits = declared["requirements"]
    assert limits["numeric_bindings"] is True
    monkeypatch.setattr(workflow_capability_registry, "_build_registry",
                        lambda: pytest.fail("Resolve each step from its published adapter instead of rebuilding every method"))
    request = compose(goal(adapter, outcome="y", features=["x"]))
    _, preview, _ = compile_intent(request, {}, frame)
    assert preview["input_checks"][0]["status"] == "passed"
    wide = frame.reindex(columns=[*frame, *map(str, range(limits["max_source_columns"]))])
    with pytest.raises(OperationValidationError, match="more than .* columns"):
        compile_intent(request, {}, wide)
    for invalid in (goal(adapter, outcome="y", features=["name"]),
                    goal("test.evidence", columns=["y", "name"], options={"paired_columns": [["y", "name"]]})):
        with pytest.raises(OperationValidationError, match="numeric source column.*name"):
            compile_intent(compose(invalid), {}, frame)


def test_unavailable_optional_engine_is_not_counted_as_a_successful_check(monkeypatch):
    from importlib import util
    method = "resample.oversample"
    details, = capability_page(capability=method)["items"]
    module = details["requirements"]["required_module"]
    find = util.find_spec
    monkeypatch.setattr(util, "find_spec", lambda name, *a: None if name == module else find(name, *a))
    with pytest.raises(OperationValidationError, match=f"blocked.*{module}"):
        compile_intent(compose(goal(method, outcome="deposits", features=["period"])), {}, data())


def test_model_terms_reference_ownership_and_sample_are_not_reinterpreted():
    import pandas as pd
    from workbench.research_orchestration import verify_single_source

    frame = pd.DataFrame({"value": [0, 1, 0, 1, 1, 0] * 5, "size": range(30), "arm": ["A", "B"] * 15})
    subset = goal("data.subset", columns=list(frame), filters=[{"column": "arm", "op": "eq", "value": "A"}])
    plain = goal("model.ols", outcome="value", predictors=["size"])
    binary = goal("model.logit", **plain["bindings"])
    terms = goal("model.ols", **plain["bindings"], polynomials=[{"column": "size", "degree": 2}], categorical=["arm"])
    point = goal("model.quadratic_stationary_point", column="size")
    white = goal("model.white_test")
    steps, _, types = compile_intent(compose(terms, point), {}, frame)
    branch = steps[0]["spec"]["branches"][0]
    assert set(types) == set(frame) and branch["polynomials"] == terms["bindings"]["polynomials"]
    assert branch["categorical"] == ["arm"] and "categorical" not in steps[0]["spec"]
    selected = dict(plain, **{"from": [1]})
    steps, _, _ = compile_intent(compose(subset, selected, white), {}, frame)
    assert steps[1]["spec"]["source"] == steps[2]["spec"]["source"]
    for invalid in (compose(plain, point), compose(binary, white), compose(plain, goal("iv.first_stage")),
                    compose(plain, subset, dict(white, **{"from": [1, 2]})),
                    compose(terms, plain, dict(goal("postestimation.lr", model_ref=1, restricted_model_ref=2),
                                               **{"from": [2]})),
                    compose(goal("postestimation.lr", model_ref="step:goal2:fit2", restricted_model_ref=1), plain),
                    compose(goal("model.ols", **plain["bindings"], categorical=["missing"])),
                    compose(goal("postestimation.discrete_change", model_ref="step:malformed", variable="size", delta=1))):
        with pytest.raises(OperationValidationError):
            compile_intent(invalid, {}, frame)
    comparison = compose(terms, plain, goal("postestimation.lr", model_ref=1, restricted_model_ref=2))
    verify_single_source(comparison)
    steps, _, _ = compile_intent(comparison, {}, frame)
    assert steps[2]["depends_on"] == ["goal1", "goal2"]
    assert steps[2]["spec"]["restricted_model_ref"] == "step:goal2:fit2"


def test_composed_model_uses_one_explicit_lineage_in_any_reference_order(tmp_path, monkeypatch):
    import pandas as pd
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_v192_agent_chain_two_period import confirm

    frame = pd.DataFrame({"active": [1] * 40 + [0] * 10, "volume": range(1, 51),
                          "height": [45, 55, 65, 63, 62] * 10})
    selected = goal("data.subset", filters=[{"column": "active", "op": "eq", "value": 1}])
    derived = goal("statistical.derive_numeric", recipes=[
        {"operator": "natural_log", "input_columns": ["volume"], "output_name": "logvolume"}])
    fit = goal("model.ols", outcome="height", predictors=["logvolume"])
    test = {**goal("model.white_test"), "from": [3]}
    for refs in ([1, 2], [2, 1]):
        model = {**fit, "from": refs}
        with pytest.raises(OperationValidationError, match="single upstream dataset"):
            compile_intent(compose(selected, derived, model), {}, frame)
        intent = compose(selected, {**derived, "from": [1]}, model, test)
        steps, _, _ = compile_intent(intent, {}, frame)
        assert set(steps[2]["depends_on"]) == {"goal1", "goal2"}
        assert steps[2]["spec"]["source"] == steps[3]["spec"]["source"] == {
            "from_step": "goal2", "output": "produced_dataset"}
    case = design_fixture(tmp_path, monkeypatch, frame)
    proposed = _execute_tool(case, "run_operation", {
        "intent": intent, "source": {"run_id": case.run_id, "node_ref": "stage:source"}})
    assert proposed.ok and proposed.output["requires_confirmation"], proposed
    done = confirm(case, proposed)
    assert done.status == "completed", done.error
    _, _, fitted, _ = case.orchestrator.context_provider.executed_workflow_results(done)
    model, = fitted["model_estimates"]["models"]
    assert model["nobs"] == 40, "Bind the most recent producer in the explicit chain, never a sibling or the raw file"


def test_native_size_checks_and_bindings_reuse_the_workflow_examples():
    import pandas as pd
    from tests.test_native_research_workflow import CASES
    from workbench.native_research import NATIVE_RESEARCH_OPERATIONS

    assert set(CASES) | {"prediction.native_forest_apply"} == set(NATIVE_RESEARCH_OPERATIONS)
    for operation, (bindings, options) in CASES.items():
        columns = {k for v in bindings.values() for k in (v if isinstance(v, list) else [v]) if isinstance(k, str)}
        source = pd.DataFrame({k: range(320) for k in columns})
        intent = compose(goal(operation, **bindings, options=options))
        steps, info, _ = compile_intent(intent, {}, source)
        assert steps[0]["spec"]["column_bindings"] == bindings
        assert "size policy" in info["assumptions"][0], operation


def test_native_model_is_checked_before_preview_and_used_only_after_confirmation(forest_project):
    api, root, run, options, _, _ = forest_project
    address = {"kind": "dataset_node", "run_id": run, "node_id": "stage:source", "artifact_id": "source_data"}
    def preview(request, saved):
        intent = compose(goal("prediction.native_forest_apply", options=saved))
        return api.post("/research/preview", params={"project_root": str(root)},
                        json={"request_id": request, "target": address, "intent": intent})
    assert preview("altered", dict(options, model_sha256="0"*64)).status_code == 422
    draft = preview("predict", options).json()
    assert draft["confirmation_required"] and not draft["operation_record_id"]
    result = _confirm(api, root, draft).json()
    assert result["status"] == "completed" and result["steps"][0]["artifact_refs"], result


def test_percentile_evidence_must_be_available_and_unambiguous():
    summary = goal("statistical.explore", operation="summarize_detail", selected_columns=["deposits"])
    recipe = {"source_column": "deposits", "percentile": 50, "comparison": "lte", "output_name": "lower"}
    derive = goal("statistical.derive_boolean", recipes=[recipe])
    grouped = goal("statistical.derived_group_summarize", groups=[recipe], summarize_columns=["deposits"])
    steps, _, _ = compile_intent(compose(summary, derive, dict(grouped, **{"from": [2]})), {}, data())
    assert steps[1]["depends_on"] == ["goal1"] and steps[2]["depends_on"] == ["goal2"]
    for goals in ((derive,), (grouped,), (summary, summary, derive),
                  (summary, goal("statistical.derive_boolean", recipes=[recipe], threshold_source="unknown"))):
        with pytest.raises(OperationValidationError, match="percentile|summary"):
            compile_intent(compose(*goals), {}, data())


def test_source_bound_test_and_approval_are_shared_by_manual_and_ask(tmp_path, monkeypatch, client):
    import pandas as pd
    from tests.test_agent_plan_preflight import _execute_tool

    frame = pd.DataFrame({"arm": ["A", "B"], "count": [5, 8], "size": [40, 50]})
    intent = compose(goal("test.proportions", columns=list(frame), options={
        "group_column": "arm", "events_column": "count", "trials_column": "size"}))
    with pytest.raises(OperationValidationError, match="goal1.*blocked"):
        compile_intent(intent, {}, pd.concat([frame, pd.DataFrame({"arm": ["C"], "count": [3], "size": [10]})]))
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.execution_policy = "proposal_only"
    root = str(case.project_root)
    body = {"request_id": "measure", "target": target(case), "intent": intent}
    from workbench.agent.workflow_contract_parts import graph
    calls = []
    validate = graph._validate_step_spec

    def observe(operation_id, spec):
        calls.append(operation_id)
        return validate(operation_id, spec)

    monkeypatch.setattr(graph, "_validate_step_spec", observe)
    draft = client.post("/research/preview", params={"project_root": root}, json=body).json()
    preview_checks = len(calls)
    calls.clear()
    assert draft["confirmation_required"] and not draft["operation_record_id"], draft
    assert "passed" in draft["research"]["assumptions"][0]
    assert draft["research"]["input_checks"] == [
        {"step_id": "goal1", "status": "passed", "code": "OWNER_CHECK_PASSED"}]
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": intent}
    result = _execute_tool(case, "run_operation", args)
    agent_checks = len(calls)
    calls.clear()
    assert result.ok and result.output["requires_confirmation"], result
    proposal = result.output["proposal"]
    assert proposal["preconditions"]["research"] == draft["research"]
    assert proposal["changes"]["steps"][0]["spec"] == draft["steps"][0]["spec"]
    from workbench.research_intents import summary
    receipt = summary(case.project_root, draft["research"], None, for_agent=True)
    assert "bindings" not in json.dumps(receipt) and receipt["assumptions"] == draft["research"]["assumptions"]
    done = _confirm(client, root, draft).json()
    assert done["status"] == "completed" and done["operation_record_id"], done
    assert (preview_checks, agent_checks, len(calls)) == (1, 1, 1), (
        "Compile the graph once per independent preview, submission or confirmation. Always recheck live sources.")


def test_named_contract_reaches_the_model_in_the_small_profile(tmp_path, monkeypatch):
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, selected

    root, args, _ = selected(tmp_path)
    operation = "model.ols"
    call = dict(args, operation_id="operation.multi_step", research_capability=operation, include_data_schema=True)
    sent = exchange(root, monkeypatch, [(CONTRACT, call)])[0]
    first, second = sent
    assert "research_capability" in json.dumps(first["tools"])
    output = replies(second)[0]["output"]
    assert output["data_schema"]["available"] and output["inspected_address"]
    info = output["research_capability"]
    assert {"run_operation", CONTRACT} <= set(output["next_actions"])
    assert info["id"] == operation and "predictors" in info["schema"]["required"]
    assert "branches" not in info["schema"]["properties"] and "step_vocabulary" not in output["contract"]
    assert len(second["tools"]) == len(first["tools"]), "Keep the small profile after an exact compose lookup"


def test_every_named_design_has_a_single_inspection_with_its_actual_intent_schema(tmp_path, monkeypatch):
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, selected
    from workbench.research_intents import catalog

    root, args, _ = selected(tmp_path)
    designs = catalog()
    calls = [(CONTRACT, dict(args, operation_id="operation.multi_step", research_capability=item["id"],
                             include_data_schema=True)) for item in designs]
    sent, _, _, _ = exchange(root, monkeypatch, *[[call] for call in calls])
    assert len(sent) == len(designs) + 1
    for item, body in zip(designs, sent[1:]):
        reply = replies(body)[-1]
        assert reply["ok"], "Accept each declared design name as well as the individual workflow capabilities"
        output = reply["output"]
        assert output["data_schema"]["available"] and output["inspected_address"]["target"]
        assert output["research_capability"]["schema"] == item["schema"]
        assert output["intent_template"] == {"design": item["id"]}
        assert "compose" not in output and "step_vocabulary" not in output["contract"]
        assert "run_operation" in output["next_actions"]
        assert body["tools"] == sent[0]["tools"] and body["messages"][0] == sent[0]["messages"][0]
        assert not any(m.get("name") == "workbench_workflow_forms" for m in body["messages"])


def test_policy_revocation_blocks_method_discovery_and_proposal(tmp_path, monkeypatch):
    import asyncio
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_research_preparation import CONTRACT
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings

    case = design_fixture(tmp_path, monkeypatch, data())
    session, core = case.orchestrator._chain("chain-a")
    save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
        payload={"deny": [{"class": "high", "operation_id": "model.genesis"}]})
    call = {"tool_call_id": "inspect", "tool_id": CONTRACT, "arguments": {
        "run_id": case.run_id, "node_id": "stage:source", "active_head_run_id": case.run_id,
        "operation_id": "operation.multi_step", "research_capability": "model.ols"}}
    scope = {"request_tool_names": [CONTRACT, "run_operation"]}
    inspection = asyncio.run(core.tool_runtime.execute(call, session_id=session, metadata=scope))
    restricted = {**call, "tool_call_id": "restricted", "arguments": {
        **call["arguments"], "research_capability": "compare_binary_specs"}}
    design = asyncio.run(core.tool_runtime.execute(restricted, session_id=session, metadata=scope))
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": compose(goal("model.ols", outcome="deposits", predictors=["period"]))}
    for result in (inspection, design, _execute_tool(case, "run_operation", args)):
        assert not result.ok and "permission" in str(result).lower() and not result.output


def test_every_declared_alternative_is_a_registered_operation():
    registered = {operation_id for operation_id, _ in OperationRegistry()._definitions}
    declared = {name: contract.completed_fit_alternative.split()[0]
                for name, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items() if contract.completed_fit_alternative}
    assert {"model.joint_f_test", "model.white_test", "model.quadratic_stationary_point"} <= set(declared)
    assert set(declared.values()) <= registered


def test_a_white_test_with_no_model_in_its_plan_is_told_to_read_the_earlier_fit():
    from workbench.agent.workflow_contract_parts.graph import validate_workflow_steps

    steps = [workflow_step("white", "model.white_test", {"branch_id": "main"})]
    with pytest.raises(OperationValidationError, match="diagnostics.white"):
        validate_workflow_steps(steps, available_columns=["y", "x"])


LMM_OPTIONS = {"subject_id": "id", "time": "t", "group": "g", "fit_method": "reml", "random_slope": False}


@pytest.mark.parametrize("operation_id, spec, family_fields", [
    ("model.ols", {"outcome": "y", "predictors": ["x"], "covariance": "robust"}, {"covariance": "robust"}),
    ("model.logit", {"outcome": "d", "predictors": ["x"], "categorical": ["g"]}, {}),
    ("model.panel_ols", {"outcome": "y", "predictors": ["x"], "entity_col": "id", "time_col": "t"},
     {"entity_col": "id", "time_col": "t"}),
    ("model.iv_2sls", {"outcome": "y", "predictors": ["x"], "iv_endog": ["e"], "iv_instruments": ["z"]},
     {"iv_endog": ["e"], "iv_instruments": ["z"]}),
    ("model.linear_mixed_effects", {"outcome": "y", "predictors": ["x"], "model_options": LMM_OPTIONS},
     {"model_options": LMM_OPTIONS}),
])
def test_a_model_family_named_as_a_step_compiles_to_one_genesis_branch(operation_id, spec, family_fields):
    source = {"from_step": "prep", "output": "produced_dataset"}
    operation, compiled = family_step(operation_id, {**spec, "source": source}, "fit")
    branch = {key: spec[key] for key in ("outcome", "predictors", "categorical") if key in spec}

    assert operation == "model.genesis" and compiled["source"] == source
    assert compiled["model_family"] == operation_id[6:]
    assert compiled["branches"] == [{"branch_id": "fit", **branch}]
    assert {key: compiled[key] for key in family_fields} == family_fields
    validate_workflow_steps([workflow_step("fit", operation, {k: v for k, v in compiled.items() if k != "source"})])


@pytest.mark.parametrize("operation_id, spec, named", [
    ("model.ols", {"outcome": "y", "predictors": ["x"], "entity_col": "id"}, ["'entity_col' was unexpected"]),
    ("model.logit", {"outcome": "y"}, ["'predictors' is a required property", "It takes outcome, predictors"]),
    ("model.linear_mixed_effects", {"outcome": "y", "predictors": ["x"]},
     ["'model_options' is a required property", "model_options requires subject_id, time, group"]),
    ("model.ols", {"outcome": "y", "predictors": ["x"], "branches": []}, ["'branches' was unexpected"]),
    ("model.did", {"did_mode": "twfe", "did_treat_col": "treated", "did_post_col": "post", "entity_col": "store",
                   "outcome": "employment", "predictors": [], "time_col": "period"},
     ["$: did_mode is one of cohort (with did_cohort_col); two_by_two (with did_treat_col, did_post_col); "
      "status (with did_status_col); got 'twfe'"]),
    ("model.did", {"did_mode": "two_by_two", "entity_col": "store", "outcome": "employment", "predictors": [],
                   "time_col": "period"}, ["$: did_mode 'two_by_two' also needs did_treat_col, did_post_col"]),
])
def test_a_flat_family_step_names_what_that_family_takes(operation_id, spec, named):
    from workbench.contracts.common.errors import OperationValidationError
    with pytest.raises(OperationValidationError) as refused:
        family_step(operation_id, spec, "fit")
    assert str(refused.value).startswith(f"workflow step fit ({operation_id}): ")
    assert all(text in str(refused.value) for text in named), str(refused.value)


@pytest.mark.parametrize("operation_id", ["model.genesis", "diagnostics.white", "model.white_test", "model.auto",
                                          "model.unknown_family", "statistical.explore", 7])
def test_only_model_families_compile_as_steps(operation_id):
    assert family_step(operation_id, {"outcome": "y", "predictors": ["x"]}, "fit") is None
    assert operation_id not in family_steps()


def test_declared_choices_reach_manual_and_agent_without_switching_design(tmp_path, monkeypatch, client):
    from tests.test_agent_plan_preflight import _execute_tool
    from workbench.refusals import refusal_fix
    from workbench.research_orchestration import validate_bindings

    case = design_fixture(tmp_path, monkeypatch, data())
    fields = dict(did_mode="twfe", did_treat_col="treated", did_post_col="post", entity_col="store",
                  outcome="employment", predictors=[], time_col="period")
    intent = compose(goal("model.did", **fields))
    body = {"request_id": "invalid-design", "target": target(case), "intent": intent}
    response = client.post("/research/preview", params={"project_root": str(case.project_root)}, json=body)
    assert response.status_code == 422
    expected = ["cohort", "two_by_two", "status"]
    assert response.json()["error"]["details"] == {"field": "intent.goals[0].bindings.did_mode", "choices": expected}
    source = {"run_id": case.run_id, "node_ref": "stage:source"}
    for form, path in [
        ({"intent": intent, "source": source}, "intent.goals[0].bindings.did_mode"),
        ({"operation_id": "operation.multi_step", "target": source, "changes": {"steps": [
            workflow_step("fit", "model.did", fields)]}}, "changes.steps[0].spec.did_mode"),
    ]:
        result = _execute_tool(case, "run_operation", form)
        assert not result.ok and result.error_details, result
        assert any(item.get("field") == path and item.get("choices") == expected
                   for item in result.error_details), result.error_details
    assert fields["did_mode"] == "twfe" and not case.orchestrator.operation_store.list_records()
    with pytest.raises(OperationValidationError) as invalid:
        validate_workflow_steps([workflow_step("fit", "model.genesis", {
            "model_family": "did", **{k: v for k, v in fields.items() if k not in {"outcome", "predictors"}},
            "branches": [model_branch("one", "employment", [])]})])
    assert refusal_fix(invalid.value) == {"field": "changes.steps[0].spec.did_mode", "choices": expected}
    with pytest.raises(OperationValidationError) as denied:
        validate_bindings({"properties": {"setting": {"enum": ["first", "second"]}}}, {"setting": "wrong"})
    assert refusal_fix(denied.value) == {"field": "setting", "choices": ["first", "second"]}


def test_every_family_step_is_published_to_the_model_and_the_contract_reader():
    from workbench.agent.context_tools_support.node_tools import _step_vocabulary_view
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.toolsets import build_chain_tool_registry, single_workflow_form
    from workbench.agent.workflow_contracts import workflow_step_vocabulary
    from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
    assert set(family_steps()) == {f"model.{name}" for name in MODEL_FAMILY_CONTRACTS}
    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda *_: {}, run_operation=lambda *_: {}, plan_analysis=lambda *_: {},
        inspect_analysis_completion=lambda *_: {})
    tool = next(t for t in single_workflow_form(registry.descriptors()) if t["tool_id"] == "run_operation")
    workflow = next(b for b in tool["input_schema"]["oneOf"]
                    if b["properties"].get("operation_id", {}).get("const") == "operation.multi_step")
    enum = workflow["properties"]["changes"]["properties"]["steps"]["items"]["properties"]["operation_id"]["enum"]
    assert set(family_steps()) <= set(enum) and "model.genesis" in enum and enum == sorted(enum)
    accepted = registry._definitions["run_operation"].input_schema
    assert "model.ols" not in json.dumps(accepted), "Families compile before validation; the wire enum stays registered steps"
    requested = ("model.ols", "model.linear_mixed_effects", "diagnostics.white", "model.missing")
    view = _step_vocabulary_view(workflow_step_vocabulary(detailed_steps=requested), requested)
    assert view["unknown_step_operation_ids"] == ["model.missing"] and "model.ols" in view["known_step_operation_ids"]
    lmm = view["step_operations"]["model.linear_mixed_effects"]
    assert lmm["required"] == ["model_options", "outcome", "predictors"]
    assert lmm["spec_schema"]["properties"]["model_options"]["required"][:3] == ["subject_id", "time", "group"]
    assert "entity_col" not in view["step_operations"]["model.ols"]["spec_schema"]["properties"]


def test_a_capability_named_as_its_own_operation_reads_the_composed_contract(tmp_path, monkeypatch):
    """Live NVIDIA, 2026-12-19: the Agent passed operation_id model.iv_2sls with research_capability
    model.iv_2sls and was refused. The intent is unambiguous, so the read is the composed contract."""
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, selected

    root, args, _ = selected(tmp_path)
    same = dict(args, operation_id="model.ols", research_capability="model.ols", include_data_schema=True)
    other = dict(args, operation_id="model.logit", research_capability="model.ols")
    sent = exchange(root, monkeypatch, [(CONTRACT, same)], [(CONTRACT, other)])[0]

    accepted, refused = replies(sent[1])[-1], replies(sent[2])[-1]
    assert accepted["ok"] and accepted["output"]["research_capability"]["id"] == "model.ols"
    assert not refused["ok"] and "operation.multi_step" in json.dumps(refused)
