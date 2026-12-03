"""First planning decisions should see the scientific facts and the contract they requested."""
import json

import pytest

from tests.test_v192_agent_request_projection import append_result, setup
from tests.test_v192_agent_prefetch import QUESTION, chain, initial_packets, panel_seed


@pytest.mark.parametrize(("outcome_type", "is_served", "alternative"), [
    ("binary", False, "logit"), ("count", False, "poisson"), ("continuous", True, None),
])
def test_seed_compatibility_before_inspecting_estimates(panel_seed, monkeypatch, outcome_type, is_served, alternative):
    from workbench.egress import EgressPolicy, save_policy
    provider, run = panel_seed
    path = run / "run_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["model_routing"].update(current_y="outcome", data_detected_y_type=outcome_type)
    path.write_text(json.dumps(manifest))
    _, _, send = chain(panel_seed, monkeypatch)
    facts, = initial_packets(send(QUESTION))
    assert facts["design"]["seed_family_serves_outcome"] is is_served
    if alternative:
        assert alternative in facts["design"]["families_serving_outcome_type"]
    else:
        assert "families_serving_outcome_type" not in facts["design"]
    save_policy(provider.project_root, EgressPolicy(columns={"outcome": "restricted"}))
    guarded, = initial_packets(send("Continue."))
    assert "seed_family_serves_outcome" not in guarded["design"]
    assert "families_serving_outcome_type" not in guarded["design"]


@pytest.mark.parametrize("contract", [
    {"op_type": "operation.multi_step", "step_vocabulary": {
        "unknown_step_operation_ids": ["unsupported.operation"], "step_operations": {}}},
    {"op_type": "operation.multi_step", "step_vocabulary": {"step_operations": {
        "test.example": {"required": ["outcome"], "optional": ["weight"],
                         "fields": {"outcome": "Selected outcome", "weight": "Optional weight"}}}}},
    {"op_type": "ols", "family_switch_requirements": {"example": {
        "required_fields": ["x"], "not_writable_fields": ["x"], "takes_model_options": False}},
     "family_switch_guidance": "Use the target family's registered fields."},
])
def test_contract_inspection_delivers_the_requested_rules(tmp_path, monkeypatch, contract):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_operation_contract", "contract",
                  {"contract": {**contract, "unrelated": "unused " * 1800}})
    body = ask("Plan the analysis.")
    message = next(m for m in body["messages"] if m.get("tool_call_id") == "contract")
    receipt = json.loads(message["content"])
    assert receipt["result_ref"]
    for key, value in contract.items():
        preview = receipt["output"]["contract"]
        if key == "family_switch_requirements":
            assert {family: group["requirements"] for group in preview["family_switch_rules"]
                    for family in group["families"]} == value
        else:
            assert preview[key] == value
    assert "unused " not in message["content"]


def test_summary_inspection_exposes_family_caution_before_another_lookup(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    caution = {"check_id": "outcome.type_served", "status": "caution",
               "evidence": {"family": "example", "outcome_type": "count"}}
    append_result(repo, "chain", "inspect_result_summary", "fit", {"result_summary": {
        "run_status": {"safe_to_interpret": "partial"}, "checks": [caution],
        "model_identity": {"model_family": "example"}, "other": "unused " * 1800}})
    body = ask("Review the fit.")
    msg = next(m for m in body["messages"] if m.get("tool_call_id") == "fit")
    output = json.loads(msg["content"])["output"]["result_summary"]
    assert output["model_identity"] == {"model_family": "example"}
    assert output["checks"] == [caution]
    assert output["run_status"]["safe_to_interpret"] == "partial"


def test_row_inspection_publishes_integer_bounds_in_the_wire_schema(tmp_path, monkeypatch):
    _, _, ask = setup(tmp_path, monkeypatch)
    body = ask("Inspect a few rows.")
    schema = next(t["function"]["parameters"] for t in body["tools"]
                  if t["function"]["name"] == "show_dataset_rows")
    assert schema["properties"]["limit"]["type"] == "integer"
    assert schema["properties"]["offset"]["type"] == "integer"


@pytest.mark.parametrize(("version", "prefix_sha256"), [
    ("v1.9.1", "f82bec98eb4b77d1b3dd314cd667b34282ed30f257c8d35a8c2e180b4f68b2eb"),
    ("737d6df7", "0f7beeca30aa8861e02787ab29ab74453a16005f5d54869321ae039f5c1c39e5"),
])
def test_released_protocol_keeps_short_view_and_exact_project_rules(version, prefix_sha256):
    import gzip
    from hashlib import sha256
    from pathlib import Path
    from workbench.agent.request_projection import compact_protocol

    evidence = Path(__file__).resolve().parents[1] / "docs/superpowers/evaluations"
    fixture = evidence / "2026-11-29-v1.9.2-agent-request-historical-protocols.json.gz"
    with gzip.open(fixture, "rt", encoding="utf-8") as stream:
        prefix = json.load(stream)[version]
    assert sha256(prefix.encode()).hexdigest() == prefix_sha256
    suffix = ("- The currently registered executable operation ids are: model.rerun.\n"
              "Project rule: 保留审批和估计对象。\n")
    result = compact_protocol(prefix + suffix)
    assert result.endswith(suffix) and len(result.encode()) < 10_000
    index = result.split("Registered workflow step IDs: ", 1)[1].split(".\n", 1)[0]
    ids = [line.strip()[2:].split(" -> ", 1)[0] for line in prefix.splitlines()
           if line.startswith("  - ") and " -> " in line]
    assert index.split(", ") == ids
    assert "postestimation.discrete_change" not in ids
    edited = prefix.replace("read-only recovery hint", "human-approved recovery hint", 1) + suffix
    assert compact_protocol(edited) == edited


def test_current_short_protocol_includes_discrete_change():
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.protocol import chain_agent_protocol
    from workbench.agent.request_projection import compact_protocol

    current = compact_protocol(chain_agent_protocol(OperationRegistry()))
    index = current.split("Registered workflow step IDs: ", 1)[1].split(".\n", 1)[0]
    assert "postestimation.discrete_change" in index.split(", ")


def test_run_operation_wire_preserves_the_registered_invocation_forms(tmp_path, monkeypatch):
    from jsonschema import Draft202012Validator
    from tests.test_v192_agent_request_projection import offered

    _, registry, ask = setup(tmp_path, monkeypatch)
    wire = Draft202012Validator(offered(ask("Plan the next operation."))["run_operation"]["parameters"])
    full_schema = next(t["input_schema"] for t in registry.descriptors() if t["tool_id"] == "run_operation")
    for variant in full_schema["oneOf"]:
        props = variant["properties"]
        if set(variant["required"]) == {"fit_ref", "playbook"}:
            fit = {"fit_ref": "a" * 64, "playbook": {"id": "two_group_two_period", "outcome": "y",
                   "group": "g", "period": "t", "control": 0, "treated": 1, "pre": 0, "post": 1}}
            for validator in (wire, Draft202012Validator(variant)):
                assert validator.is_valid(fit)
                assert not validator.is_valid({"fit_ref": fit["fit_ref"]})
                assert not validator.is_valid({"playbook": fit["playbook"]})
                assert not validator.is_valid({**fit, "changes": {}})
            continue
        if "operation_id" not in props:
            field, = variant["required"]
            value = "opreq:" + "a" * 32 + ":0" if field == "request_ref" else "a"
            assert wire.is_valid({field: value})
            assert not wire.is_valid({field: value, "changes": {}})
            continue
        operation = props["operation_id"]["const"]
        required = {"operation_id": operation, "target": {}, "preconditions": {}, "changes": {},
                    "evidence_refs": ["source"], "expected_effect": ["effect"], "risks": ["risk"]}
        assert wire.is_valid(required)
        if props.get("operation_version", {}).get("const") == "v1":
            assert not wire.is_valid({**required, "operation_version": "unregistered"})
        assert not wire.is_valid({**required, "plan_step_id": "step"})
        assert not wire.is_valid({**required, "request_ref": "ref"})
        assert not wire.is_valid({k: v for k, v in required.items() if k != "changes"})
        for field, value in (("prepare_only", True), ("method_choice_reasons", [{"reason": "design"}])):
            assert wire.is_valid({**required, field: value}) == (field in props)
    assert not wire.is_valid({})
