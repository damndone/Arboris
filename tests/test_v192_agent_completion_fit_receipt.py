import asyncio
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.test_v192_agent_chain_two_period import confirm, design_fixture
from tests.test_agent_plan_preflight import _arguments
from workbench.agent.completion import _Products


QUESTION = "Estimate the two-group two-period DID effect on earnings."
DESIGN = {"id": "two_group_two_period", "outcome": "earnings", "group": "exposed",
          "period": "later", "treated": 1, "control": 0, "pre": 0, "post": 1}


def entry(kind, payload, **identity):
    return SimpleNamespace(entry_type=kind, session_id="chain-session", payload=payload, idempotency=identity)


@pytest.mark.parametrize("codes", [(0, 1, 0, 1), ("old", "new", 1, 0)])
def test_completed_registered_fit_binds_numeric_question_and_current_command(tmp_path, monkeypatch, codes):
    from workbench.agent.completion_fit_receipt import fit_delivery
    from workbench.agent.playbook_chains import fit_reference

    control, treated, before, after = codes
    selected = dict(DESIGN, control=control, treated=treated, pre=before, post=after)
    frame = pd.DataFrame([(g, t, 7 * (g == treated) * (t == after) + d)
                          for g in (control, treated) for t in (before, after) for d in range(9)],
                         columns=["exposed", "later", "earnings"])
    if isinstance(control, str):
        frame.loc[len(frame)] = [control, before, None]
    frame["spending"] = frame["earnings"]
    case = design_fixture(tmp_path, monkeypatch, frame)
    args = {**_arguments(case, []), "changes": {"playbook": selected}}
    proposal = _ask(case, args)
    record = confirm(case, proposal)
    assert record.status == "completed"
    card = {**proposal.output["proposal"], "command_id": "ask"}
    source = {**card["target"], "sha256": card["preconditions"]["source_artifact_fingerprint"]}
    address = {"target": {k: source[k] for k in ("node_ref", "run_id")},
               "preconditions": {k: card["preconditions"][k] for k in
                                 ("active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")}}
    ref = fit_reference(session_id="chain-session", command_id="ask", source=source,
                        inspected_address=address, playbook_id=DESIGN["id"])
    entries = [
        entry("message", {"role": "user", "command_id": "ask", "content": QUESTION}),
        entry("design_advice_delivered", {"advice": {"source": source, "playbook_id": DESIGN["id"]}, "fit_ref": ref}),
        entry("tool_intent", {"command_id": "ask", "invocation_id": "inv",
              "tool_call": {"tool_id": "run_operation", "arguments": {"fit_ref": ref, "playbook": dict(selected)}}}),
        entry("custom_message", {"message_type": "operation_proposal", "proposal": card}, key="inv", stage="operation_proposal"),
        entry("custom_message", {"message_type": "operation_confirmation", "operation_record_id": record.record_id,
              "confirmation": {**card, "status": "confirmed", "actor_type": "user"}}),
        entry("custom_message", {"message_type": "operation_result", "operation_result": {
              "operation_id": record.operation_id, "record_id": record.record_id, "status": "completed",
              "outputs": record.outputs}}),
    ]

    def check(question=QUESTION, branch=None):
        return fit_delivery(case.project_root, question, entries if branch is None else branch, _Products(case.project_root))

    original_open = Path.open
    def bounded_reads(path, *args, **kwargs):
        if path.suffix in {".csv", ".parquet"} or path.parent.name == "model_results":
            pytest.fail(f"Completion read observation-sized content: {path}")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as guarded:
        guarded.setattr(Path, "open", bounded_reads)
        result = check()
    assert result["missing"] == []
    assert result["evidence"]["estimate"] == pytest.approx(7)
    assert result["evidence"]["source"] == source
    assert check(branch=entries[:-1])["missing"]
    assert check(branch=entries[:1] + entries[2:])["missing"]
    translated = "请用两组两期双重差分估计政策对收入的影响。"
    entries[0].payload["content"] = translated
    assert check(translated)["missing"] == []
    for amended in (" Also compute the median.", " Provide a plot.", " Report cluster-robust uncertainty."):
        entries[0].payload["content"] = QUESTION + amended
        mixed = check(QUESTION + amended)
        assert mixed is None or mixed["missing"]
    entries[0].payload["content"] = QUESTION
    other = "Estimate the two-group two-period DID effect on spending."
    entries[0].payload["content"] = other
    assert check(other)["missing"]
    natural = "Use a two-group two-period DID to estimate the average change in spending after the intervention."
    entries[0].payload["content"] = natural
    assert check(natural)["missing"]
    entries[0].payload["content"] = QUESTION
    design = entries[2].payload["tool_call"]["arguments"]["playbook"]
    design.update(treated=0, control=1)
    assert check()["missing"]
    design.update(selected)
    store = case.orchestrator.operation_store
    fit_child = next(r for r in store.list_records() if r.workflow_step_id == "fit")
    receipt = store.records_dir / (fit_child.record_id + ".jsonl")
    held = receipt.rename(receipt.with_suffix(".held"))
    assert check()["missing"] == ["question:fit_step_receipt"]
    held.rename(receipt)
    run_id = result["evidence"]["model"]["run_id"]
    path = next((case.project_root / "runs" / run_id / "model_results" / "inference_kernels").glob("ols_*.json"))
    path.write_text("{}")
    assert check()["missing"]


def _ask(case, arguments):
    return asyncio.run(case.orchestrator.tool_registry("chain-a").execute({
        "tool_id": "run_operation", "tool_call_id": "fit", "arguments": arguments,
    }, session_id="chain-session", metadata={"command_id": "ask"}))


def slope_case(tmp_path, monkeypatch):
    frame = pd.DataFrame({"distance": list(range(30)), "fare": [3 * i + i % 2 for i in range(30)]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    step = {"step_id": "slope", "operation_id": "model.genesis", "spec": {"model_family": "ols",
            "branches": [{"branch_id": "fit", "outcome": "fare", "predictors": ["distance"]}]}}
    return case, step


def test_direct_ols_requires_exact_formula_registered_products_and_receipt(tmp_path, monkeypatch):
    from workbench.agent.completion_fit_receipt import fit_delivery

    case, step = slope_case(tmp_path, monkeypatch)
    proposal = _ask(case, _arguments(case, [step]))
    record = confirm(case, proposal)
    assert record.status == "completed"

    def check(question):
        entries = [entry("message", {"role": "user", "command_id": "ask", "content": question}),
                   entry("custom_message", {"message_type": "operation_result", "operation_result": {
                       "record_id": record.record_id, "status": "completed", "operation_id": record.operation_id}})]
        return fit_delivery(case.project_root, question, entries, _Products(case.project_root))

    for question in ("Fit OLS fare ~ distance.", "请用普通最小二乘拟合 fare ~ distance。"):
        result = check(question)
        assert result["missing"] == [] and result["evidence"]["term"] == "distance"
        assert result["evidence"]["estimate"] == pytest.approx(3.0033370412)
    assert check("Fit OLS distance ~ fare.")["missing"]
    for question in ("Fit OLS fare ~ distance. Test the residuals.", "请用普通最小二乘拟合 fare ~ distance，并检验残差。"):
        result = check(question)
        assert result is None or result["missing"]
