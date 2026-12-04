"""Only the report's approved producers can supply previous-workflow sources."""

import asyncio

from tests.test_agent_workflow_integration import IdleAdapter
from workbench.agent.core import AgentCore
from workbench.agent.plan_control import PlanControl
from tests.test_read_only_analysis import _explore
from tests.test_v192_agent_completion_plan_obligations import SESSION, approve, call, execute, runtime_for, step
from workbench.agent.approved_report_sources import resolve_approved_report_sources


def test_required_report_steps_resolve_only_on_the_approved_source_and_session(tmp_path):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Count the regions and report the result."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    ops = [_explore("counts", "region"), {"step_id": "report", "operation_id": "report.compose",
           "spec": {"formats": ["html"], "required_steps": ["counts"]}}]
    steps = [step(op["step_id"], op["operation_id"], op["step_id"]) for op in ops]
    steps[1]["depends_on"] = ["counts"]
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    arguments = {"question": question, "steps": steps, "criteria": ["Counts", "Report"],
        "completion": {"scope": "analysis", "playbooks": ["panel"], "source": source, "requirements": [
            {"id": op["step_id"], "covers": [{"criterion_index": i}], "operation": op} for i, op in enumerate(ops)]}}
    saved = call(runtime, "update_plan", arguments)
    approve(runtime, saved["plan"]["version"])

    def resolve(session=SESSION, target=source, report=ops[1]):
        return resolve_approved_report_sources(runtime.project_root, session_id=session, target=target, report_step=report)

    assert resolve() == []
    assert execute(runtime, ops[0])["executed"]
    result, = resolve()
    assert result["step_id"] == "counts" and result["operation_id"] == "statistical.explore"
    assert result["operation_record_id"] and result["artifacts"][0]["artifact_type"] == "statistical_exploration"
    assert len(result["artifacts"][0]["sha256"]) == 64
    foreign = "main-session"
    runtime.orchestrator.register_main(foreign, AgentCore(runtime.repository, runtime.orchestrator.events,
                                                         IdleAdapter(), session_id=foreign))
    runtime.repository.append(foreign, "message", {"role": "user", "content": question})
    registry = runtime.orchestrator.tool_registry("project")
    other = asyncio.run(registry.execute({"tool_call_id": "plan", "tool_id": "update_plan", "arguments": arguments},
                                        session_id=foreign))
    assert other.ok and other.output["saved"]
    PlanControl(runtime.project_root, runtime.repository, foreign).approve(other.output["plan"]["version"])
    assert resolve(foreign) == []
    assert resolve(target={**source, "sha256": "0" * 64}) == []
    assert resolve(target={**source, "artifact_id": "other"}) == []
    assert resolve(report={**ops[1], "spec": {**ops[1]["spec"], "formats": ["html", "pdf"]}}) == []


def test_mixed_workflow_keeps_the_approved_external_receipt_and_exact_local_steps(tmp_path):
    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Combine the completed region counts with the two approved grouped summaries."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    old, first, second = [_explore(k, v) for k, v in (("old", "region"), ("first", "group"), ("second", "region"))]
    report = {"operation_id": "report.compose", "step_id": "report",
              "spec": {"formats": ["html"], "required_steps": ["second", "old", "first"]}}
    ops = [old, first, second, report]
    steps = [step(op["step_id"], op["operation_id"], op["step_id"]) for op in ops]
    steps[2]["depends_on"] = ["first"]
    steps[3]["depends_on"] = ["second", "old"]
    source = {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id}
    contract = {"scope": "analysis", "playbooks": ["panel"], "source": source, "requirements": [
        {"id": op["step_id"], "covers": [{"criterion_index": i}], "operation": op} for i, op in enumerate(ops)]}
    saved = call(runtime, "update_plan", {"question": question, "steps": steps,
                                          "criteria": [op["step_id"] for op in ops], "completion": contract})
    approve(runtime, saved["plan"]["version"])

    def resolve(*local):
        return resolve_approved_report_sources(runtime.project_root, session_id=SESSION, target=source,
                                               report_step=report, local_steps=local)
    assert resolve(first, second) == []
    assert execute(runtime, old)["executed"]
    external, = resolve(first, second)
    assert external["step_id"] == "old" and external["operation_record_id"]
    assert resolve(first, _explore("second", "group")) == []
    assert resolve(first, first, second) == []
    assert resolve(second, first) == []
    assert resolve(first, _explore("different", "region")) == []
