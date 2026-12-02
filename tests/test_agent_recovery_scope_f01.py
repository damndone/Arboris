"""Recovery at the public prompt boundary, replaying the 2026-12-02 DID session."""
import asyncio
import json

import pytest

from tests.test_agent_core_restart import ProcessLost, setup
from workbench.agent.model import ModelStreamEvent
from workbench.agent.plans import PlanStep, PlanStore, approve, merge
from workbench.agent.report_tools import report_read_tool
from workbench.agent.request_details import request_details_tool
from workbench.agent.skill_tools import skill_tool_definitions
from workbench.agent.tools import ToolDefinition, ToolRegistry, ToolVisibleError


class Script:
    def __init__(self, batches):
        self.batches = iter(batches)
        self.round = 0

    async def stream(self, request):
        batch = next(self.batches, None)
        self.round += 1
        if batch is ProcessLost:
            raise ProcessLost()
        if batch is None:
            yield ModelStreamEvent.text_delta(request.request_id, "Independent work finished.")
            yield ModelStreamEvent.done(request.request_id)
        else:
            for i, (name, arguments) in enumerate(batch):
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": f"call-{self.round}-{i}", "tool_id": name, "arguments": arguments})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")


RUN_ID = "20261202_174355_153666_69444aab"


@pytest.mark.parametrize("name,arguments,reason", [
    ("read_reports", {"report_id": "html", "run_id": RUN_ID}, "REPORT_NOT_FOUND"),
    ("inspect_request_details", {"references": ["oprec_ab02016b93070ffdaf8b9063"]}, "receipt is unavailable"),
    ("inspect_builtin_skills", {"action": "load", "selector": "difference-in-differences"}, "SKILL_NOT_FOUND"),
])
def test_recorded_lookup_failures_preserve_receipts_and_continue(tmp_path, name, arguments, reason):
    (tmp_path / "runs" / RUN_ID).mkdir(parents=True)
    runtime = ToolRegistry()
    for tool in [report_read_tool(tmp_path, session_id="session-a"),
                 request_details_tool(tmp_path, "session-a", ()),
                 *skill_tool_definitions(tmp_path, session_id="session-a")]:
        runtime.register(tool)
    script = Script([[(name, arguments)], [(name, arguments)]])
    core, _, repo = setup(tmp_path, script, runtime=runtime)
    answer = asyncio.run(core.prompt("Check the available evidence.", budget={"max_steps": 8, "timeout_s": 30}))
    receipts = [json.loads(e.payload["content"]) for e in repo.get_branch("session-a")
                if e.payload.get("role") == "tool"]
    assert len(receipts) == 2 and all(reason in r["error_details"][0]["message"] for r in receipts)
    assert not any(e.entry_type == "analysis_step_failure" for e in repo.get_branch("session-a"))
    assert "Independent work finished." in answer


@pytest.mark.parametrize("mode", ["queued", "next_request", "restart", "dependency_blocked"])
def test_exhausted_fit_does_not_block_independent_step(tmp_path, mode):
    attempted = []

    def execute(arguments, context):
        op = arguments["operation_id"]
        attempted.append(op)
        if op == "model.genesis":
            raise ToolVisibleError("singular design")
        return {"saved": True}

    runtime = ToolRegistry()
    runtime.register(ToolDefinition(tool_id="run_operation", version="v1", input_schema={"type": "object"},
                                    side_effect="proposal", handler=execute))
    fit = ("run_operation", {"operation_id": "model.genesis"})
    independent = ("run_operation", {"operation_id": "data.describe"})
    batches = [[fit], [fit]]
    if mode == "queued":
        batches[-1].extend([fit, independent])
    elif mode == "restart":
        batches.append(ProcessLost)
    else:
        batches.append([fit, independent])
    core, store, repo = setup(tmp_path, Script(batches), runtime=runtime)
    plan = merge(None, question="Analyze the sources", criteria=[], steps=(
        PlanStep("fit", "Fit", ("model.genesis",)),
        PlanStep("independent", "Describe data", ("data.describe",),
                 depends_on=("fit",) if mode == "dependency_blocked" else ())),
        budget=None, allowed_classes=None)
    PlanStore(repo.root).save("session-a", approve(plan))
    command = core.prompt("Analyze the sources", budget={"max_steps": 8, "timeout_s": 30})
    if mode == "restart":
        with pytest.raises(ProcessLost):
            asyncio.run(command)
        turn, = store.list_active()
        resumed, _, repo = setup(tmp_path, Script([[fit, independent]]), runtime=runtime, create=False)
        answer = asyncio.run(resumed.resume(turn.turn_id))
    else:
        answer = asyncio.run(command)
    if mode == "dependency_blocked":
        assert attempted == ["model.genesis", "model.genesis"]
        assert "singular design" in answer and "Next" in answer
        return
    assert attempted == ["model.genesis", "model.genesis", "data.describe"]
    assert "Independent work finished." in answer and "singular design" in answer
    assert len([e for e in repo.get_branch("session-a") if e.entry_type == "analysis_step_failure"]) == 2


def test_distinct_bound_did_estimators_on_one_source_have_separate_budgets(tmp_path):
    from workbench.agent.plans import PlanProposalRef
    from workbench.agent.proposals import ProposalStore

    runtime = ToolRegistry()
    attempted = []

    def fit(arguments, context):
        ref = arguments.get("proposal_ref")
        attempted.append(ref)
        if ref == refs[0]:
            raise ToolVisibleError("CS fit failed")
        return {"saved": True}

    runtime.register(ToolDefinition(tool_id="run_operation", version="v1", input_schema={"type": "object"},
                                    side_effect="proposal", handler=fit))
    script = Script([])
    core, _, repo = setup(tmp_path, script, runtime=runtime)
    proposals = ProposalStore(repo.root)
    refs = [PlanProposalRef.of(proposals.create(session_id="session-a", chain_id="chain-a",
            operation_id="model.genesis", target={"run_id": RUN_ID, "artifact_id": "panel"},
            preconditions={}, changes={"model": family}, evidence_refs=[], expected_effect=[], risks=[],
            plan_only=True)).to_dict() for family in ("cs_did", "sa_did")]
    steps = tuple(PlanStep(name, name, ("model.genesis",), proposal_ref=PlanProposalRef.from_dict(ref))
                  for name, ref in zip(("CS", "SA"), refs, strict=True))
    plan = merge(None, question="Compare both DID estimators", criteria=[], steps=steps,
                 budget=None, allowed_classes=None)
    PlanStore(repo.root).save("session-a", approve(plan))
    cs, sa = [("run_operation", {"proposal_ref": ref}) for ref in refs]
    tuned_inline = ("run_operation", {"operation_id": "model.genesis",
                    "target": {"run_id": RUN_ID, "artifact_id": "panel"}, "changes": {"tolerance": 0.2}})
    script.batches = iter([[cs], [cs], [cs, tuned_inline, sa]])
    answer = asyncio.run(core.prompt(plan.question, budget={"max_steps": 8, "timeout_s": 30}))
    assert attempted == [refs[0], refs[0], refs[1]]
    assert "Independent work finished." in answer and "CS fit failed" in answer

def test_unverified_proposal_selectors_share_the_unknown_operation_budget(tmp_path):
    runtime = ToolRegistry()
    attempted = []

    def refuse(arguments, context):
        attempted.append(arguments)
        raise ToolVisibleError("unavailable selector")

    runtime.register(ToolDefinition(tool_id="run_operation", version="v1", input_schema={"type": "object"},
                                    side_effect="proposal", handler=refuse))
    calls = [("run_operation", {"proposal_ref": {"proposal_id": f"made_up_{i}", "revision": 1,
                                                "fingerprint": str(i) * 64}}) for i in range(3)]
    core, _, _ = setup(tmp_path, Script([calls]), runtime=runtime)
    answer = asyncio.run(core.prompt("Fit the model.", budget={"max_steps": 8, "timeout_s": 30}))
    assert len(attempted) == 2
    assert "unavailable selector" in answer and "Next" in answer
