"""A step that failed twice is closed; independent approved steps of the same request still run."""
import asyncio
import json

import pytest

from tests.test_agent_core_restart import ProcessLost, setup
from workbench.agent.model import ModelStreamEvent
from workbench.agent.plans import PlanProposalRef, PlanStep, PlanStore, approve, merge
from workbench.agent.proposals import ProposalStore
from workbench.agent.recovery import prepare_completion_recovery
from workbench.agent.tools import ToolDefinition, ToolRegistry, ToolVisibleError

SOURCE = {"run_id": "run-1", "artifact_id": "panel"}
BUDGET = {"max_steps": 12, "timeout_s": 30}


class Script:
    def __init__(self, batches):
        self.batches, self.round = iter(batches), 0

    async def stream(self, request):
        batch, self.round = next(self.batches, None), self.round + 1
        if batch is ProcessLost:
            raise ProcessLost()
        if batch is None:
            yield ModelStreamEvent.text_delta(request.request_id, "Independent work finished.")
            yield ModelStreamEvent.done(request.request_id, "stop")
            return
        for index, arguments in enumerate(batch):
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_call_id": f"call-{self.round}-{index}", "tool_id": "run_operation", "arguments": arguments})
        yield ModelStreamEvent.done(request.request_id, "tool_calls")


def runtime(attempted, fails):
    def execute(arguments, context):
        attempted.append(arguments)
        if fails(arguments):
            raise ToolVisibleError("singular design")
        return {"saved": True}

    tools = ToolRegistry()
    tools.register(ToolDefinition(tool_id="run_operation", version="v1", input_schema={"type": "object"},
                                  side_effect="proposal", handler=execute))
    return tools


def save_plan(repository, *steps):
    plan = approve(merge(None, question="Analyze the sources", criteria=[], steps=steps, budget=None, allowed_classes=None))
    PlanStore(repository.root).save("session-a", plan)
    return plan


def fit(family, **changes):
    return {"operation_id": "operation.multi_step", "target": SOURCE, "changes": {
        "steps": [{"step_id": "fit", "operation_id": "model.genesis", "spec": {"model_family": family, **changes}}]}}


def run(core):
    return asyncio.run(core.prompt("Analyze the sources", budget=BUDGET))


FIT, DESCRIBE = {"operation_id": "model.genesis"}, {"operation_id": "data.describe"}
IS_FIT = lambda arguments: arguments["operation_id"] == "model.genesis"  # noqa: E731


@pytest.mark.parametrize("batches", [
    [[FIT], [FIT, FIT, DESCRIBE]], [[FIT], [FIT], [FIT, DESCRIBE]], [[FIT], [FIT], [DESCRIBE]],
])
def test_an_independent_approved_step_runs_after_the_failed_one(tmp_path, batches):
    attempted = []
    core, _, repository = setup(tmp_path, Script(batches), runtime=runtime(attempted, IS_FIT))
    save_plan(repository, PlanStep("fit", "Fit", ("model.genesis",)), PlanStep("describe", "Describe", ("data.describe",)))
    answer = run(core)
    assert attempted == [FIT, FIT, DESCRIBE]
    assert answer.startswith("Independent work finished.")
    receipts = [json.loads(e.payload["content"]) for e in repository.get_branch("session-a") if e.payload.get("role") == "tool"]
    assert receipts[1]["bounded_recovery"]["independent_steps"] == ["describe"]
    closed = [item for item in receipts if item.get("error") == "analysis_recovery_limit"]
    assert all(item["output"] == {"executed": False} and "singular design" in item["error_details"][0]["message"]
               for item in closed)


def test_the_closed_step_stays_closed_after_a_restart(tmp_path):
    attempted = []
    tools = runtime(attempted, IS_FIT)
    core, store, repository = setup(tmp_path, Script([[FIT], [FIT], ProcessLost]), runtime=tools)
    save_plan(repository, PlanStep("fit", "Fit", ("model.genesis",)), PlanStep("describe", "Describe", ("data.describe",)))
    with pytest.raises(ProcessLost):
        run(core)
    turn, = store.list_active()
    resumed, _, _ = setup(tmp_path, Script([[FIT, DESCRIBE]]), runtime=tools, create=False)
    asyncio.run(resumed.resume(turn.turn_id))
    assert attempted == [FIT, FIT, DESCRIBE]


@pytest.mark.parametrize("steps", [
    (PlanStep("fit", "Fit", ("model.genesis",)), PlanStep("describe", "Describe", ("data.describe",), depends_on=("fit",))),
    (PlanStep("fit", "Fit", ("model.genesis",)),),
    (),
])
def test_without_an_independent_approved_step_the_request_still_stops(tmp_path, steps):
    attempted = []
    core, _, repository = setup(tmp_path, Script([[FIT], [FIT, DESCRIBE], [DESCRIBE]]), runtime=runtime(attempted, IS_FIT))
    if steps:
        save_plan(repository, *steps)
    answer = run(core)
    assert attempted == [FIT, FIT]
    assert "singular design" in answer and "Partially complete" in answer


def test_an_unapproved_plan_does_not_extend_the_request(tmp_path):
    attempted = []
    core, _, repository = setup(tmp_path, Script([[FIT], [FIT], [DESCRIBE]]), runtime=runtime(attempted, IS_FIT))
    draft = merge(None, question="Analyze the sources", criteria=[], budget=None, allowed_classes=None, steps=(
        PlanStep("fit", "Fit", ("model.genesis",)), PlanStep("describe", "Describe", ("data.describe",))))
    PlanStore(repository.root).save("session-a", draft)
    run(core)
    assert attempted == [FIT, FIT]


def test_returning_to_a_closed_step_ends_the_request(tmp_path):
    attempted = []
    core, _, repository = setup(tmp_path, Script([[FIT], [FIT], [FIT], [DESCRIBE]]), runtime=runtime(attempted, IS_FIT))
    save_plan(repository, PlanStep("fit", "Fit", ("model.genesis",)), PlanStep("describe", "Describe", ("data.describe",)))
    answer = run(core)
    assert attempted == [FIT, FIT] and "singular design" in answer


@pytest.mark.parametrize("prepared", [True, False])
def test_two_estimators_on_one_source_have_their_own_attempts(tmp_path, prepared):
    attempted = []
    core, _, repository = setup(tmp_path, Script([]), runtime=runtime(attempted, lambda a: a in (cs, fit("cs_did", b=1))))
    steps, calls = [], []
    for family in ("cs_did", "sa_did"):
        ref = PlanProposalRef.of(ProposalStore(repository.root).create(
            session_id="session-a", chain_id="chain-a", preconditions={}, evidence_refs=[], expected_effect=[], risks=[],
            plan_only=True, operation_id="operation.multi_step", target=SOURCE, changes=fit(family)["changes"])) if prepared else None
        steps.append(PlanStep(family, family, ("model.genesis",), proposal_ref=ref))
        calls.append({"plan_step_id": family} if prepared else fit(family))
    cs, sa = calls
    save_plan(repository, *steps)
    tuned = fit("cs_did", b=1)
    core.adapter.batches = iter([[cs], [cs], [cs, tuned, sa]])
    answer = run(core)
    assert attempted == [cs, cs, sa]
    assert answer.startswith("Independent work finished.")
    final = next(e.payload for e in reversed(repository.get_branch("session-a")) if e.payload.get("role") == "assistant")
    listed, = final["undone_operations"]
    assert listed["reason"] == "singular design"


def test_another_method_does_not_replace_the_closed_step(tmp_path):
    attempted = []
    logit = {"operation_id": "model.genesis", "changes": {"model_family": "logit"}}
    core, _, repository = setup(tmp_path, Script([[FIT], [FIT], [logit, DESCRIBE]]), runtime=runtime(attempted, IS_FIT))
    save_plan(repository, PlanStep("fit", "Fit", ("model.genesis",)), PlanStep("describe", "Describe", ("data.describe",)))
    run(core)
    assert attempted == [FIT, FIT, DESCRIBE]


def test_rewording_a_request_never_buys_another_attempt(tmp_path):
    attempted = []
    core, _, repository = setup(tmp_path, Script([[fit("cs_did"), fit("cs_did", b=2), fit("cs_did", b=3)]]),
                                runtime=runtime(attempted, lambda _: True))
    run(core)
    assert len(attempted) == 2


def test_invented_references_share_one_limit(tmp_path):
    attempted = []
    calls = [{"proposal_ref": {"proposal_id": f"made_up_{i}", "revision": 1, "fingerprint": str(i) * 64}} for i in range(3)]
    core, _, _ = setup(tmp_path, Script([calls]), runtime=runtime(attempted, lambda _: True))
    run(core)
    assert len(attempted) == 2


def test_a_closed_last_step_is_not_sent_back_for_repair(tmp_path):
    core, _, repository = setup(tmp_path, Script([[FIT], [FIT]]), runtime=runtime([], IS_FIT))
    save_plan(repository, PlanStep("fit", "Fit", ("model.genesis",)))
    run(core)
    command = next(e.payload["command_id"] for e in repository.get_branch("session-a")
                   if e.entry_type == "analysis_step_failure")
    core._active_command_id, core._user_text, core._steps_used = command, "Analyze the sources", 0
    payload = {"stop_reason": "stop", "completion_check": {"status": "partial", "missing": ["plan:step:fit"],
               "recovery_action": "inspect_and_repair", "recovery_scope": "plan_steps"}}
    entry = next(iter(repository.get_branch("session-a")))
    assert prepare_completion_recovery(core, payload, entry) is False
