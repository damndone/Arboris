"""Approval-time checks use only the declared input, never a guessed replacement value."""
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool
from tests.test_manual_operations import _confirm, client
from tests.test_v192_agent_chain_two_period import design_fixture
from workbench.agent.plan_preflight import check_workflow_inputs
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import compile_intent


def network(columns, nodes):
    return {"step_id": "ties", "operation_id": "network.centrality",
            "spec": {"input_mode": "frame", "column_bindings": {"matrix_columns": columns, "label_column": "label"},
                     "options": {"input_form": "adjacency_matrix", "nodes": nodes}}}


def sample(value):
    return {"step_id": "sample", "operation_id": "data.subset",
            "spec": {"filters": [{"column": "category", "op": "eq", "value": value}]}}


@pytest.mark.parametrize("values", [[0, 1], ["north", "south", "west", "north"]])
def test_method_refusal_is_visible_before_execution_and_matches_the_evidence(values):
    from workbench.agent.workflow_capability_adapters import get_workflow_capability_adapter

    frame = pd.DataFrame({"arm": values * (40 // len(values)), "response": range(40)})
    operation = "test.causal_direction"
    role = {"columns": ["arm", "response"]}
    intent = {"design": "compose", "goals": [{"capability": operation, "bindings": role}]}
    steps, preview, _ = compile_intent(intent, {}, frame)
    assert preview["input_checks"] == [{"step_id": "goal1", "status": "deferred", "code": "METHOD_NOT_APPLICABLE"}]
    checks = []
    check_workflow_inputs([SimpleNamespace(**step) for step in steps], frame, checks)
    adapter = get_workflow_capability_adapter("statistical_test")
    request = adapter.validate_request(operation, {"operation_id": operation, **steps[0]["spec"]})
    row, = adapter.execute(frame, request).payload["result"]["results"]
    assert row["status"] == "refused" and not {"statistic", "p_value", "effect"}.intersection(row)
    assert checks[0]["incompatible_columns"] == row["incompatible_columns"] == ["arm"]
    assert checks[0]["alternatives"] == row["alternatives"]
    from workbench.services.operation_presentation import reviewed_effects

    direct = []
    check_workflow_inputs([SimpleNamespace(**step) for step in steps], frame, direct, direct=True)
    assert [(check["code"], check.get("alternatives")) for check in direct] == [
        ("METHOD_NOT_APPLICABLE", row["alternatives"])
    ], "Direct proposals need the same data-dependent verdict as planned work"
    assert row["reason"] in reviewed_effects(direct)[0]
    assert all(value in preview["assumptions"][0] for value in [row["reason"], *row["alternatives"]])
    with pytest.raises(OperationValidationError, match="focus"):
        compile_intent({"design": "compose", "goals": [{"capability": operation,
                       "bindings": {**role, "options": {"focus": ["arm", "arm"]}}}]}, {}, frame)


def test_compiled_request_stays_isolated_until_the_declaration_or_validator_changes(monkeypatch):
    from dataclasses import replace
    from workbench.contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS as steps
    from workbench.research_contracts import input_request, workflow_compilation
    from workbench.services import workflow_capability_adapters as adapters
    from workbench.services.workflow_capability_registry import ExecutionCapabilities

    frame = pd.DataFrame({"x": range(20), "y": [1, 2] * 10})
    op = "test.evidence"
    spec = {"input_mode": "frame", "column_bindings": {"columns": ["x", "y"]}, "options": {}}
    adapter = adapters.get_workflow_capability_adapter("statistical_test")
    calls = []

    def validate(operation_id, request):
        calls.append(operation_id)
        return adapter.validate_request(operation_id, request)

    registered = replace(adapter, validate_request=validate)
    monkeypatch.setitem(adapters._ADAPTERS, adapter.adapter_key, registered)
    with workflow_compilation():
        steps.resolve(op).request(spec)["column_bindings"]["columns"].clear()
        assert spec["column_bindings"]["columns"] == ["x", "y"]
        live = ExecutionCapabilities()
        for change in ("same", "revision", "validator"):
            if change == "revision":
                monkeypatch.setitem(steps, op, steps[op])
            if change == "validator":
                monkeypatch.setitem(adapters._ADAPTERS, adapter.adapter_key, replace(registered))
            normalized, _ = live.require(op).execute_with_context(
                frame, input_request(op, spec), revision=steps.revision)
            normalized["column_bindings"]["columns"].clear()
            assert spec["column_bindings"]["columns"] == ["x", "y"]
    assert calls == [op] * 3, "Invalidate on registry or validator changes only"


@pytest.mark.parametrize("direct", [False, True])
def test_grouped_welch_uses_each_regions_own_pair_of_arms(direct):
    from workbench.services.workflow_capability_registry import workflow_capability_registry

    frame = pd.DataFrame({"region": ["west"] * 8 + ["east"] * 8, "arm": list("aaaabbbbccccdddd"),
                          "cost": list(range(16))})
    operation = "test.t_tests"
    spec = {"input_mode": "frame", "column_bindings": {"columns": ["cost", "arm"]},
            "options": {"group_column": "arm", "by_group": "region"}}
    step = SimpleNamespace(step_id="compare", operation_id=operation, spec=spec, depends_on=[])
    checks = []
    check_workflow_inputs([step], frame, checks, direct=direct)
    assert checks[0]["status"] == "deferred" and "group" in checks[0]["message"].lower()
    _, result = workflow_capability_registry().require(operation).execute_with_context(
        frame, {"operation_id": operation, **spec})
    assert result.payload["ledger_count"] == 2
    checks.clear()
    many = pd.concat([frame] * 4, ignore_index=True)
    check_workflow_inputs([step], many.assign(region=range(len(many))), checks, direct=direct)
    assert checks[0]["status"] == "blocked" and "50" in checks[0]["message"]


@pytest.mark.parametrize("direct", [False, True])
def test_input_limit_precedes_deferral_and_statistical_preflight(direct, monkeypatch):
    from workbench import statistical_tests
    from workbench.research_contracts import MAX_WORKFLOW_ROWS
    from workbench.services.workflow_requests import preflight_statistical

    frame = pd.DataFrame(1, index=range(MAX_WORKFLOW_ROWS + 1), columns=["count", "total", "a", "b", "c"])
    operation = "test.proportions"
    spec = {"input_mode": "frame", "column_bindings": {"columns": ["count", "total"]},
            "options": {"events_column": "count", "trials_column": "total"}}
    step = SimpleNamespace(step_id="test", operation_id=operation, spec=spec, depends_on=[])
    monkeypatch.setattr(statistical_tests, "assess_test_inputs", lambda *_: pytest.fail(
        "Reject inputs outside the adapter limit before scanning their values"))
    checks = []
    check_workflow_inputs([step], frame, checks, direct=direct)
    assert checks[0]["status"] == "blocked" and str(MAX_WORKFLOW_ROWS) in checks[0]["message"]
    with pytest.raises(ValueError, match=str(MAX_WORKFLOW_ROWS)):
        preflight_statistical(frame, {"operation_id": operation, **spec})


def test_minimum_columns_is_checked_without_a_minimum_distinct_count():
    from workbench.research_actions import _unmet_on_source

    name = "test.discrete_causal_graph"
    hint = {"capability": name}
    assert _unmet_on_source(hint, 1000, [{}]) == {name: {"min_columns": 2}}
    assert _unmet_on_source(hint, 1000, [{}, {}]) == {}


@pytest.mark.parametrize("key,value", [
    ("permission", "unrestricted"), ("max_rows", 100001), ("min_columns", True),
    ("min_columns", -1), ("min_complete_rows", 0), ("min_distinct", 2.5),
])
def test_method_limits_cannot_overwrite_another_policy(monkeypatch, key, value):
    from dataclasses import replace
    from workbench.services.operation_catalog import research_requirements
    from workbench.statistical_tests import TEST_FAMILIES

    family = "causal_direction"
    name = f"test.{family}"
    original = TEST_FAMILIES[family]
    before = research_requirements(name)
    with monkeypatch.context() as changes, pytest.raises(OperationValidationError, match="input_limits"):
        values = {**original.input_limits, key: value}
        changes.setitem(TEST_FAMILIES, family, replace(original, input_limits=values))
        research_requirements(name)
    assert research_requirements(name) == before


def test_dedicated_operations_use_one_registered_route_per_identity(monkeypatch):
    from workbench.api import app
    from workbench.services import operation_catalog as catalog

    rows = catalog.DEDICATED_ROUTES
    paths = app.openapi()["paths"]
    for identity, _, path, confirmation, *_ in rows:
        for url in (path, confirmation):
            if url:
                assert "post" in paths.get(url, {}), f"Register POST {url} for {identity} before publishing its route."
    first = next(row for row in rows if row[3] and row[2] != row[3])
    bad = (*first[:3], "/wrong-confirmation", *first[4:])
    monkeypatch.setattr(catalog, "DEDICATED_ROUTES", (*rows, bad))
    with pytest.raises(ValueError, match="DEDICATED_ROUTES"):
        catalog.operation_guide(first[0])
    with pytest.raises(ValueError, match="DEDICATED_ROUTES"):
        catalog.operation_catalog(dedicated_operations=tuple(map(catalog.dedicated_route, (first, bad))))


def test_each_composable_capability_publishes_only_the_requirements_its_owner_enforces():
    from workbench.research_contracts import unmet_input_limits
    from workbench.research_orchestration import capability_page, compose_roles, operation_for, validate_bindings
    from workbench.services.operation_catalog import DEDICATED_ROUTES, research_contract
    from workbench.research_specifications import STANDALONE_OPERATIONS
    from workbench.contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS as steps

    dedicated = {entry[0] for entry in DEDICATED_ROUTES}
    mappings = {"confirmation": "confirmation_policy", "consumes_frame": "consumes_input_frame",
                "produces_dataset": "produced_dataset_kind", "accepted_datasets": "accepted_dataset_kinds",
                "produces_models": "produces_model_branches", "model_roles": "model_reference_fields",
                "model_families": "accepted_model_families", "model_covariances": "accepted_model_covariances",
                "linear_and_polynomial_degree": "required_polynomial_degree",
                "requires_percentiles_for": "percentile_inputs", "constraints": "proposal_notes"}
    present = set()
    missing = set()
    pages = range(0, capability_page()["total"], 20)
    for summary in (item for offset in pages for item in capability_page(offset=offset)["items"]):
        name = summary["id"]
        item, = capability_page(capability=name)["items"]
        if item["route"] not in {"workflow", "model"}:
            if name == "operation.multi_step":
                expected = "container"
            elif name in dedicated or name in steps and steps[name].risk_level == "high":
                expected = "dedicated"
            else:
                assert name in STANDALONE_OPERATIONS
                expected = "proposal"
            assert item["route"] == expected and item["reason"], "Publish each operation's registered route and condition."
            assert "schema" not in item and compose_roles([name]) == {}
            with pytest.raises(OperationValidationError):
                operation_for(name)
            continue
        contract = research_contract(operation_for(name))
        requirements = item["requirements"]
        assert requirements["permission"] and requirements["input_check"] == contract.input_check
        for key, attr in mappings.items():
            value = getattr(contract.step, attr)
            if value or key == "consumes_frame":
                assert requirements[key] == (list(value) if isinstance(value, tuple) else value), (name, key)
                present.add(key)
            else:
                assert key not in requirements, (name, key)
                missing.add(key)
        schema = item["schema"]
        published = compose_roles([name])[name]
        assert set(published["required"] + published["optional"]) == set(schema["properties"])
        with pytest.raises(OperationValidationError):
            validate_bindings(schema, {"unknown_role": "x"})
        limits = contract.limits()
        assert all(requirements[k] == v for k, v in limits.items())
        if "max_rows" in limits:
            rows = limits["max_rows"]
            columns = [{}] * limits["max_source_columns"]
            assert not unmet_input_limits(limits, rows, columns)
            assert unmet_input_limits(limits, rows + 1, columns) == {"max_rows": rows}
            assert unmet_input_limits(limits, rows, columns + [{}]) == {"max_source_columns": len(columns)}
        if "min_complete_rows" in limits:
            rows = limits["min_complete_rows"]
            columns = [{"distinct_non_null": 5}] * limits["min_columns"]
            assert not unmet_input_limits(limits, rows, columns)
            assert unmet_input_limits(limits, rows - 1, columns) == {"min_complete_rows": rows}
            assert unmet_input_limits(limits, rows, columns[:-1])["min_columns"] == len(columns)
    assert present == set(mappings)
    assert missing == set(mappings) - {"confirmation", "consumes_frame"}


def test_structural_request_validation_is_shared_but_method_inputs_are_checked_again(monkeypatch):
    from dataclasses import replace
    from workbench.agent import workflow_capability_adapters as adapters
    from workbench.agent.workflow_contracts import workflow_compilation

    op = "test.causal_direction"
    adapter = adapters.get_workflow_capability_adapter("statistical_test")
    validated = []

    def observed(operation_id, request):
        validated.append(operation_id)
        return adapter.validate_request(operation_id, request)

    monkeypatch.setitem(adapters._ADAPTERS, adapter.adapter_key, replace(adapter, validate_request=observed))
    frame = pd.DataFrame({"arm": [0, 1] * 20, "response": range(40)})
    intent = {"design": "compose", "goals": [{"capability": op, "bindings": {"columns": ["arm", "response"]}}]}
    with workflow_compilation():
        _, first, _ = compile_intent(intent, {}, frame)
        assert first["input_checks"][0]["code"] == "METHOD_NOT_APPLICABLE"
        with pytest.raises(OperationValidationError, match="constant|one distinct"):
            compile_intent(intent, {}, frame.assign(arm=1))
        assert validated == [op], "Use one normalized request for validation, column extraction and preflight"
        intent["goals"][0]["bindings"]["options"] = {"seed": 0}
        compile_intent(intent, {}, frame)
        assert validated == [op, op]


@pytest.mark.parametrize("step,reason", [
    (network(["north", "south"], ["North"]), "row order"),
    (network(["south", "north"], ["north"]), "exact"),
    (sample("b lue"), "filter"),
])
def test_invalid_source_roles_never_reach_approval(tmp_path, monkeypatch, step, reason):
    frame = pd.DataFrame({"category": ["secret_blue", "red"], "label": ["South", "North"],
                          "north": [1, 0], "south": [0, 1]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    request = _arguments(case, [step])
    request["target"].pop("artifact_id")
    denied = _execute_tool(case, "run_operation", request)
    assert not denied.ok, "Check the normalized direct input before requesting confirmation"
    assert reason in str(denied.error_details) and "secret_blue" not in str(denied.error_details)
    spec = step["spec"]
    intent = {"design": "compose", "goals": [{"capability": step["operation_id"],
              "bindings": {**spec["column_bindings"], "options": spec["options"]} if "column_bindings" in spec else spec}]}
    with pytest.raises(OperationValidationError, match=reason):
        compile_intent(intent, {}, frame)


@pytest.mark.parametrize("step", [network(["south", "north"], ["North"]), sample("red")])
def test_valid_steps_keep_their_review_policy(tmp_path, monkeypatch, step):
    from workbench.http.agent_operation_routes import _run_read_only_proposal

    frame = pd.DataFrame({"category": ["blue", "red"], "label": ["South", "North"],
                          "north": [1, 0], "south": [0, 1]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        case.project_root, case.orchestrator, proposal, actor)
    ready = _execute_tool(case, "run_operation", _arguments(case, [step]))
    expected = "requires_confirmation" if step["operation_id"] == "data.subset" else "executed"
    assert ready.ok and ready.output.get(expected), ready.output


def test_derived_steps_keep_their_own_source():
    frame = pd.DataFrame({"category": ["blue", "red"]})
    later = sample("created_later")
    later["spec"]["source"] = {"from_step": "upstream", "output": "produced_dataset"}
    checks = []
    check_workflow_inputs([SimpleNamespace(**later, depends_on=["upstream"])], frame, checks)
    assert checks[0]["code"] == "UPSTREAM_SOURCE_PENDING", "Never test a derived role against the original frame"


def test_labeled_network_is_discoverable_and_bound_identically_in_preview_and_agent(client, tmp_path, monkeypatch):
    import json
    from tests.test_research_intents import target
    from workbench.mcp_client import connect
    from workbench.research_orchestration import capability_page

    entry, = capability_page(capability="network.centrality")["items"]
    assert "labeled_matrix" in entry["schema"]["properties"]["options"]["properties"]["input_form"]["enum"]
    frame = pd.DataFrame({"station": ["South", "North"], "north": [1, 0], "south": [0, 1]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.execution_policy = "proposal_only"
    root = str(case.project_root)
    bindings = {"matrix_columns": ["north", "south"], "label_column": "station",
                "options": {"input_form": "labeled_matrix", "nodes": ["north"]}}
    intent = {"design": "compose", "goals": [{"capability": "network.centrality", "bindings": bindings}]}
    body = {"request_id": "network", "target": target(case), "intent": intent}
    preview = client.post("/research/preview", params={"project_root": root}, json=body).json()
    assert preview["confirmation_required"] and not preview["operation_record_id"], preview
    with connect(root, case.run_id, "stage:source", case.artifact_id) as remote:
        detail, = remote.capabilities(capability="network.centrality")["items"]
        assert detail["schema"] == entry["schema"]
        review = remote.call_tool("arboris_preview_compose", intent)
        assert not review["isError"] and review["structuredContent"]["status"] == "awaiting_confirmation"
        assert "South" not in json.dumps(review)
    agent = _execute_tool(case, "run_operation", {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
                                                 "intent": intent})
    assert agent.ok and agent.output["requires_confirmation"], agent
    assert agent.output["proposal"]["changes"]["steps"][0]["spec"] == preview["steps"][0]["spec"]
    result = _confirm(client, root, preview).json()
    assert result["status"] == "completed" and result["steps"][0]["artifact_refs"], result


def test_matrix_preflight_preserves_strict_form_and_checks_ties_before_approval():
    frame = pd.DataFrame({"label": ["South", "North"], "north": [1, 0], "south": [0, 1]})
    spec = network(["north", "south"], ["north"])["spec"]
    goal = {"capability": "network.centrality", "bindings": {**spec["column_bindings"], "options": spec["options"]}}
    intent = {"design": "compose", "goals": [goal]}
    with pytest.raises(OperationValidationError, match="row order.*labeled_matrix"):
        compile_intent(intent, {}, frame)
    spec["options"]["input_form"] = "labeled_matrix"
    for change, reason in [([1, 1], "self-ties"), ([0, 0], "not symmetric"), ([2, 0], "0 or 1")]:
        with pytest.raises(OperationValidationError, match=reason):
            compile_intent(intent, {}, frame.assign(north=change))


@pytest.mark.parametrize("options,reason", [
    ({"nodes": ["unknown"]}, "exact"), ({}, "self-ties"),
])
def test_edge_list_rejects_bad_identities_before_approval_and_dense_allocation(monkeypatch, options, reason):
    from workbench import network_analysis as network

    frame = pd.DataFrame({"origin": ["private_name", "b"], "destination": ["b", "c" if options else "b"]})
    bindings = {"source_column": "origin", "target_column": "destination",
                "options": {"input_form": "edge_list", **options}}
    intent = {"design": "compose", "goals": [{"capability": "network.centrality", "bindings": bindings}]}
    original = network.np.zeros

    def bounded(shape, *args, **kwargs):
        assert shape != (3, 3), "Reject unknown nodes before allocating the dense adjacency matrix"
        return original(shape, *args, **kwargs)

    monkeypatch.setattr(network.np, "zeros", bounded)
    with pytest.raises(OperationValidationError, match=reason) as caught:
        compile_intent(intent, {}, frame)
    assert "private_name" not in str(caught.value)
    with pytest.raises(network.NetworkInputError, match=reason):
        network.network_centrality(frame, {**bindings, **bindings["options"]})


def test_one_bound_adapter_for_columns_and_readiness_without_an_outer_scope(monkeypatch):
    from dataclasses import replace
    from workbench.agent import workflow_capability_adapters as adapters

    lookups, validations = [], []
    original = adapters.get_workflow_capability_adapter
    key = "statistical_test"
    adapter = original(key)

    def lookup(name):
        lookups.append(name)
        return original(name)

    def validate(op, request):
        validations.append(op)
        return adapter.validate_request(op, request)

    monkeypatch.setitem(adapters._ADAPTERS, key, replace(adapter, validate_request=validate))
    monkeypatch.setattr(adapters, "get_workflow_capability_adapter", lookup)
    frame = pd.DataFrame({"x": [0, 1] * 20, "y": range(40)})
    op = "test.causal_direction"
    step = SimpleNamespace(step_id="a", operation_id=op, depends_on=[], spec={
        "input_mode": "frame", "column_bindings": {"columns": ["x", "y"]}, "options": {},
    })
    checks = []
    assert check_workflow_inputs([step], frame, checks) == {"x", "y"}
    assert checks[0]["code"] == "METHOD_NOT_APPLICABLE"
    assert (lookups, validations) == ([key], [op]), "Bind the adapter once and check the same normalized request"


@pytest.mark.parametrize("outcomes, predictors, error", [
    (["$10", "$11", "$14", None], ["1", "3", "2", "inf"], None),
    ([1, 2, None, 4], [1., float("inf"), 0., 2.], "nonfinite"),
    ([1, 2, None, 4], [None, None, 2, None], "no complete"),
])
def test_model_preflight_uses_only_complete_rows_without_copying_a_dense_table(
    outcomes, predictors, error, monkeypatch
):
    from workbench.agent.plan_model_inputs import check_model_inputs

    frame = pd.DataFrame({"y": outcomes, "x": predictors, "unused": float("inf")}, index=[2, 2, 2, 5])
    original = frame.copy()
    spec = {"model_family": "ols", "branches": [{"outcome": "y", "predictors": ["x"]}]}
    with monkeypatch.context() as guard:
        guard.setattr(pd.DataFrame, "to_numpy",
                      lambda *a, **k: pytest.fail("Check each numeric column without allocating a dense input table"))
        if error:
            with pytest.raises(ValueError, match=error):
                check_model_inputs(frame, spec)
        else:
            assert check_model_inputs(frame, spec)
    pd.testing.assert_frame_equal(frame, original)


def test_complete_iv_sample_preserves_values_positions_and_extension_types():
    from workbench.agent import plan_model_inputs
    from workbench.design_precheck import assess_model_inputs

    data = pd.DataFrame({
        "y": ["$7", "$4", "$9", "$3", "$2", "$8"], "x": [-0., 4., 2., 7., 1., 3.],
        "d": pd.array([2**62 + 1, 3, None, 1, 2, 7], dtype="Int64"),
        "z": pd.array([7, None, 2, 9, 5, 3], dtype="UInt64"),
    }, index=[1, 3, 2, 1, 2, 3])
    spec = {"model_family": "iv_2sls", "iv_endog": ["d"], "iv_instruments": ["z"],
            "branches": [{"outcome": "y", "predictors": ["x"]}]}
    original = data.copy()
    expected = plan_model_inputs._coerce(data.copy(), "y", ["x", "d", "z"]).dropna()
    received = []

    def inspect(rows, *roles):
        received.append(rows)
        return True

    assert assess_model_inputs(data, spec, coerce=plan_model_inputs._coerce, prepare_iv=inspect)
    assert len(received) == 1
    pd.testing.assert_frame_equal(received[0], expected, check_exact=True)
    assert received[0]["x"].to_numpy().tobytes() == expected["x"].to_numpy().tobytes()
    pd.testing.assert_frame_equal(data, original, check_exact=True)


@pytest.mark.parametrize("values", [
    [" $2.1 ", "3%", "¥2,200", "€4"], ["not numeric"] * 4, ["1", "£5", None, "0"],
    [None, float("nan"), None, None], [2, "£5", None, "0.1"], ["", "10%", 3, None],
    pd.array([1, None, 2, 0], dtype="Int64"), pd.array([True, False, None, False], dtype="boolean"),
])
def test_workbench_uses_the_frozen_fit_column_semantics(values):
    from workbench.design_precheck import coerce_model_columns
    from workbench.econometrics import fit_support

    frame = pd.DataFrame({"y": values, "x": ["3", None, "A", "4"], "z": list("aabb")}, index=[2, 1, 2, 7])
    names = ["x", "z", "missing"]
    try:
        expected = fit_support._ensure_numeric_x(fit_support._ensure_numeric_y(frame.copy(), "y"), names)
    except ValueError as error:
        with pytest.raises(ValueError) as caught:
            coerce_model_columns(frame.copy(), "y", names)
        assert str(caught.value) == str(error)
    else:
        pd.testing.assert_frame_equal(expected, coerce_model_columns(frame.copy(), "y", names), check_exact=True)


@pytest.mark.parametrize("predictors", [[], ["x"]])
def test_iv_preflight_calls_the_frozen_constructor_with_identical_buffers(monkeypatch, predictors):
    from linearmodels import iv
    from workbench.design_precheck import prepare_iv_inputs
    from workbench.econometrics import panel_iv

    data = pd.DataFrame({"y": [1., 3., 7.], "x": [2, 4, 9], "d": [9, 1, 8], "z": [0, 1, 0]}, index=[2, 2, 0])
    calls = []
    monkeypatch.setattr(iv, "IV2SLS", lambda *args: calls.append(args))
    args = (data, "y", predictors, ["d"], ["z"])
    panel_iv._iv_2sls_without_incomplete_rows(iv, *args)
    assert prepare_iv_inputs(*args)
    expected, received = calls
    for old, new in zip(expected, received, strict=True):
        compare = pd.testing.assert_series_equal if isinstance(old, pd.Series) else pd.testing.assert_frame_equal
        compare(old, new, check_exact=True)
    assert not prepare_iv_inputs(data.astype({"d": bool}), *args[1:])
    assert len(calls) == 2
