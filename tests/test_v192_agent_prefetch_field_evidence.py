"""Only an inspected field of the intended source can satisfy a field-only request."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, SOURCE_REF, panel_seed
from workbench.agent.completion import _Products
from workbench.agent.prefetch_field_evidence import field_delivery, is_field_question
from workbench.repository.session_log import session_payload_digest
from workbench.agent.tool_receipts import _identity, RECEIPT_STAGE
from workbench.artifacts import write_json
from workbench.agent.initial_plan_facts import facts_message
from workbench.egress import INITIAL_PLAN_FACTS_SCHEMA

QUESTION = 'Is the site variable numerical or categorical? Answer with "numerical" or "categorical".'


def inspection(run, *, field="site", dtype="int64", level=None, ok=True, sent=None, resolved=None):
    address = dict(owner_run_id=RUN_ID, active_head_run_id=RUN_ID, op_node_id=SOURCE_REF)
    call = dict(tool_call_id="read", tool_id="inspect_data_schema", arguments=dict(address if sent is None else sent))
    identity = dict(session_id="session", command_id="ask", provider_step=1, tool_call_id="read",
                    invocation_id="invoke")
    schema = dict(available=True, columns=[dict(name=field, dtype=dtype)])
    if level:
        schema["declared_metadata"] = {"measurement_level": {field: level}}
    output = dict(**(address if resolved is None else resolved), data_schema=schema, node_hash="b" * 64)
    result = dict(ok=ok, error=None, output=output)
    payload = dict(**_identity(**identity, tool_call=call), tool_result=result)
    write_json(run / "node_index.json", {SOURCE_REF: {"node_hash": "b" * 64}})
    return [SimpleNamespace(entry_type="tool_intent", session_id="session", created_at=datetime.now(timezone.utc).isoformat(),
                            payload=dict(**identity, tool_call=call)),
            SimpleNamespace(entry_type="tool_receipt", session_id="session", entry_id="receipt-id",
                            idempotency=dict(key="invoke", stage=RECEIPT_STAGE,
                                             payload_sha256=session_payload_digest("tool_receipt", payload)), payload=payload)]


def delivery(panel_seed, entries, question=QUESTION):
    root = panel_seed[0].project_root
    return field_delivery(root, question, entries, _Products(root))


@pytest.mark.parametrize(("level", "answer"), [("nominal", "categorical"), ("ordinal", "categorical"),
                                                ("scale", "numerical"), ("count", "numerical")])
def test_declaration_overrides_storage(panel_seed, level, answer):
    result = delivery(panel_seed, inspection(panel_seed[1], level=level))
    assert result["missing"] == []
    assert result["evidence"]["classification"] == answer
    assert result["evidence"]["field"] == "site"


@pytest.mark.parametrize("kwargs", [dict(field="elsewhere", level="nominal"), dict(ok=False, level="ordinal"),
                                    dict(dtype="int64")])
def test_unrelated_or_ambiguous_evidence_needs_specific_repair(panel_seed, kwargs):
    result = delivery(panel_seed, inspection(panel_seed[1], **kwargs))
    assert result["missing"] and "site" in result["next_step"]
    assert "update_plan" not in result["next_step"]


@pytest.mark.parametrize("extra", [" Also fit a model.", " Report a chart.", " Compare the two groups."])
def test_compound_request_keeps_existing_gate(panel_seed, extra):
    assert delivery(panel_seed, [], QUESTION + extra) is None


def test_named_csv_must_feed_the_inspected_node(panel_seed):
    result = delivery(panel_seed, inspection(panel_seed[1], level="nominal"),
                      "The data is in the CSV file other.csv. " + QUESTION)
    assert result["missing"]


@pytest.mark.parametrize("sent", [None, dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF)])
@pytest.mark.parametrize(("values", "basis"), [(["Yes", "No"], "registered_boolean_domain"), (["1", "2"], "text_storage"),
                                                (["dog", "tree"], "text_storage"),
                                                (["Yes", "No", "Unknown"], "text_storage")])
def test_registered_text_domain(panel_seed, values, basis, sent):
    """User decision 2026-12-11: a field stored as text is categorical; a registered Yes/No domain says so too."""
    import json
    import pyarrow as pa
    import pyarrow.parquet as pq
    from workbench.artifacts import register_artifact

    _, run = panel_seed
    source = run / "processed/cleaned_dataset.parquet"
    pq.write_table(pa.table({"site": values}), source, row_group_size=1)
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] not in ("cleaned_dataset", "data_profile")]
    write_json(index_path, index)
    register_artifact(run, "cleaned_dataset", source, "processed_data", "cleaning", [])
    profile = run / "staged/data_profile.json"
    write_json(profile, dict(row_count=len(values), columns={"site": {"dtype": "str", "unique_count": len(values)}}))
    register_artifact(run, "data_profile", profile, "profile", "profiling", ["cleaned_dataset"])

    entries = inspection(run, dtype="str", sent=sent)
    result = delivery(panel_seed, entries)
    assert result["missing"] == [] and result["evidence"]["classification"] == "categorical"
    assert result["evidence"]["basis"] == basis
    assert "Yes" not in json.dumps(result)
    source.write_bytes(source.read_bytes() + b"changed")
    assert delivery(panel_seed, entries)["evidence"]["basis"] == "text_storage"


def test_denied_field_stale_node_and_unbound_receipts(panel_seed):
    from workbench.egress import save_policy, EgressPolicy
    provider, run = panel_seed
    entries = inspection(run, level="scale")
    assert delivery(panel_seed, entries[1:])["missing"]
    write_json(run / "node_index.json", {SOURCE_REF: {"node_hash": "c" * 64}})
    assert delivery(panel_seed, entries)["missing"]
    entries = inspection(run, level="scale")
    save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
    assert delivery(panel_seed, entries)["missing"]


def test_scoped_prefetch_requires_registered_source_and_server_digest(panel_seed):
    import json
    from workbench.agent.plan_preflight import registered_workflow_source
    provider, _ = panel_seed
    pin = registered_workflow_source(provider.project_root, {"run_id": RUN_ID, "node_ref": SOURCE_REF})
    facts = {"schema": INITIAL_PLAN_FACTS_SCHEMA, "source": pin.view(),
             "dataset": {"columns": [{"name": "site", "dtype": "bool"}]}}
    content = facts_message(facts, "Prefetched.")
    p = dict(message_type="agent_data_prefetch", audience="model", name="workbench_data_prefetch",
             content=content, metadata={"source_run_id": RUN_ID})
    entry = SimpleNamespace(entry_type="custom_message", entry_id="e", payload=p, idempotency=dict(
        key="ask", stage="first_turn_prefetch", payload_sha256=session_payload_digest("custom_message", p)))
    assert delivery(panel_seed, [entry])["evidence"]["classification"] == "categorical"
    entry.payload["content"] = content.replace(pin.sha256, "f" * 64)
    assert delivery(panel_seed, [entry])["missing"]
    entry.idempotency["payload_sha256"] = session_payload_digest("custom_message", p)
    assert delivery(panel_seed, [entry])["missing"]


@pytest.mark.parametrize("question", [
    "Researchers recorded repeated observations. Would you classify the field region as numeric or categorical?",
    "The observations describe several regions. Please classify region as categorical or numerical.",
    "请问字段region是数值型还是分类型？",
])
def test_varied_field_questions_without_dataset_or_format_assumptions(question):
    assert is_field_question(question)


@pytest.mark.parametrize("extra", [
    ' Answer with "numerical" or "categorical" and explain the group difference.',
    ' Output the result and fit a linear model.',
    ' The dataset contains regional indicators, please report their means.',
])
def test_mixed_format_and_substantive_clauses_are_preserved(extra):
    assert not is_field_question("Is region categorical or numerical?" + extra)


def test_the_head_the_tool_resolved_binds_a_call_that_left_it_out(panel_seed):
    sent = dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF)
    result = delivery(panel_seed, inspection(panel_seed[1], level="nominal", sent=sent))
    assert result["missing"] == []
    assert result["evidence"]["classification"] == "categorical"


@pytest.mark.parametrize(("sent", "resolved"), [
    (dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF, active_head_run_id="other_head"), None),
    (dict(owner_run_id="other_run", op_node_id=SOURCE_REF), None),
    (dict(owner_run_id=RUN_ID, op_node_id="stage:other"), None),
    (dict(owner_run_id=RUN_ID), None),
    (dict(op_node_id=SOURCE_REF), None),
    (dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF), dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF)),
    (dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF), dict(owner_run_id=RUN_ID, op_node_id=SOURCE_REF,
                                                            active_head_run_id=7)),
])
def test_an_address_the_call_sent_must_be_the_one_inspected(panel_seed, sent, resolved):
    result = delivery(panel_seed, inspection(panel_seed[1], level="nominal", sent=sent, resolved=resolved))
    assert result["missing"] == ["field_measurement_level:site"]


def test_a_call_that_sends_the_published_coordinate_names_binds(panel_seed):
    """Panels acdd6305 and e6e8a150: after run_id/node_id became the published names, every 007 receipt was dropped
    and a correct first answer was sent back to work for up to 24 requests."""
    sent = dict(run_id=RUN_ID, node_id=SOURCE_REF)
    result = delivery(panel_seed, inspection(panel_seed[1], level="nominal", sent=sent))
    assert result["missing"] == [] and result["evidence"]["classification"] == "categorical"


@pytest.mark.parametrize("sent", [dict(run_id="other_run", node_id=SOURCE_REF), dict(run_id=RUN_ID, node_id="stage:other"),
                                  dict(run_id=RUN_ID), dict(owner_run_id=RUN_ID, run_id="other_run", op_node_id=SOURCE_REF)])
def test_a_published_name_still_has_to_address_the_inspected_node(panel_seed, sent):
    result = delivery(panel_seed, inspection(panel_seed[1], level="nominal", sent=sent))
    assert result["missing"] == ["field_measurement_level:site"]



def _numeric_profile(run, *, dtype="float64", distinct=24, inputs=("cleaned_dataset",)):
    from workbench.artifacts import register_artifact
    import json

    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "data_profile"]
    write_json(index_path, index)
    profile = run / "staged/data_profile.json"
    write_json(profile, dict(row_count=100, columns={"site": {"dtype": dtype, "unique_count": distinct}}))
    register_artifact(run, "data_profile", profile, "profile", "profiling", list(inputs))


@pytest.mark.parametrize(("dtype", "distinct", "answer"), [("float64", 24, "numerical"), ("int64", 11, "numerical"),
                                                          ("int64", 10, None), ("int64", 3, None)])
def test_a_numeric_field_with_many_distinct_values_is_numerical(panel_seed, dtype, distinct, answer):
    """User decision 2026-12-11: more than ten distinct numeric values is a quantity; fewer may be category codes."""
    _numeric_profile(panel_seed[1], dtype=dtype, distinct=distinct)
    result = delivery(panel_seed, inspection(panel_seed[1], dtype=dtype))
    assert result["evidence"].get("classification") == answer
    if answer:
        assert result["evidence"]["basis"] == "registered_profile_values"
    else:
        assert f"only {distinct} distinct values" in result["next_step"]


@pytest.mark.parametrize("kwargs", [dict(dtype="int64"), dict(inputs=("another_dataset",))])
def test_a_profile_of_another_storage_or_source_does_not_classify(panel_seed, kwargs):
    _numeric_profile(panel_seed[1], **kwargs)
    result = delivery(panel_seed, inspection(panel_seed[1], dtype="float64"))
    assert result["missing"] == ["field_measurement_level:site"]


def test_a_field_question_is_sent_back_for_evidence_once_across_its_commands(tmp_path):
    """User decision 2026-12-11: qrdata 007 and 009 were sent back three times over two commands (24 and 29 requests)."""
    import asyncio

    from tests.test_agent_completion_recovery import DraftAdapter
    from tests.test_agent_core_restart import setup

    async def scenario():
        adapter = DraftAdapter(); core, _, repo = setup(tmp_path, adapter)
        core.completion_check = lambda: {'status': 'partial', 'missing': ['field_measurement_level:site'],
                                         'recovery_action': 'inspect_and_repair', 'recovery_scope': 'focused_evidence',
                                         'next_step': 'Check the data dictionary.'}
        await core.prompt(QUESTION, budget={'max_steps': 6, 'timeout_s': 30})
        await core.prompt(QUESTION, budget={'max_steps': 6, 'timeout_s': 30})
        recoveries = [e for e in repo.get_branch('session-a') if e.payload.get('message_type') == 'completion_recovery']
        assert len(recoveries) == 1 and recoveries[0].payload['recovery_scope'] == 'focused_evidence'
        assert len(adapter.requests) == 3
    asyncio.run(scenario())
