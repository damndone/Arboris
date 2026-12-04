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
