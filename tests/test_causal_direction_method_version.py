"""New causal direction tests use method version 2, and every reader sees an undetermined order as undetermined."""
import json

import numpy as np
import pandas as pd
import pytest
from pypdf import PdfReader

from tests.test_data_column_cast import _source_project
from tests.test_workflow_runtime import _compile
from tests.workflow_fixtures import dependent_step, workflow_step
from workbench import statistical_tests
from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result
from workbench.agent.workflow import WorkflowExecutor
from workbench.agent.workflow_runtime import build_workflow_step_executor, collect_post_estimation_results

UNDETERMINED = "the causal order is not determined"


def exchangeable():
    half = np.random.default_rng(3).laplace(size=(100, 2))
    return pd.DataFrame(np.vstack([half, half[:, ::-1]]), columns=["left", "right"])


def directed():
    cause, noise, other = np.random.default_rng(5).laplace(size=(3, 200))
    return pd.DataFrame({"cause": cause, "effect": 0.8 * cause + noise, "other": other})


def execute(tmp_path, frame, *, report=True):
    root, run_id, artifact = _source_project(tmp_path, frame)
    steps = [workflow_step("direction", "test.causal_direction", {
        "input_mode": "frame", "column_bindings": {"columns": list(frame)}, "options": {"bootstrap_replications": 50}})]
    if report:
        steps.append(dependent_step("report", "report.compose", ["direction"], {"required_steps": ["direction"]}))
    draft = _compile((run_id, artifact), frame, workflow_id="wf", steps=steps)
    state = WorkflowExecutor(root).execute(draft, build_workflow_step_executor(root, draft))
    assert state.status == "completed", {key: step.error for key, step in state.steps.items()}
    entry, = [item for item in collect_post_estimation_results(root, run_id, keep_latest=True)
              if item["operation_id"] == "test.causal_direction"]
    return root, draft, entry


def finding(entry):
    row, = entry["result"]["result"]["results"][:1]
    return row, row["effect"]


def test_a_new_test_records_version_two_and_reports_no_direction_when_none_is_separated(tmp_path):
    root, draft, entry = execute(tmp_path, exchangeable())
    row, effect = finding(entry)
    assert row["method_version"] == 2
    assert effect["direct_edge"] is None and effect["causal_relation_estimate"] == "order undetermined"
    assert effect["direction_determined"] is False and row["statistic"] is None and row["p_value"] is None
    run = root / "runs" / draft.target["run_id"]
    html = (run / "reports/wf.html").read_text()
    lines = [line for page in PdfReader(run / "reports/wf.pdf").pages for line in page.extract_text().splitlines()]
    assert max(map(len, lines[lines.index("Analysis results"):])) < 90, "Wrap a finding, or the page cuts it off"
    pdf = " ".join(" ".join(line.removeprefix("- ") for line in lines).split())
    for text in (html, pdf):
        assert "Causal direction" in text and UNDETERMINED in text and "Method version 2." in text
        assert "Descriptive statistics" not in text
        assert "left, right: the causal order is not determined" in text and "Effect" not in text


def test_the_agent_reads_every_pair_whole(tmp_path):
    frame = directed()
    _, _, entry = execute(tmp_path, frame, report=False)
    rows = entry["result"]["result"]["results"]
    assert len(rows) == 3
    public, _ = _public_operation_artifact_result("workflow_capability_result", {"result": entry["result"]})
    assert public["findings"] == {row["test_id"]: row["effect"]["conclusion"] for row in rows}
    assert "causal relation: cause causes effect" in public["findings"]["causal_direction:cause:effect"]


@pytest.mark.parametrize("frame", [exchangeable(), directed()])
def test_a_saved_version_one_result_is_read_as_saved(tmp_path, monkeypatch, frame):
    with monkeypatch.context() as before:
        before.setattr(statistical_tests, "METHOD_VERSIONS", (1,))
        root, draft, entry = execute(tmp_path, frame)
    run = root / "runs" / draft.target["run_id"]
    record, = [item for item in json.loads((run / "artifacts_index.json").read_text())["artifacts"]
               if item["artifact_id"] == entry["artifact_id"]]
    saved = (run / record["path"]).read_bytes()
    monkeypatch.setattr(statistical_tests, "causal_directions", lambda *a, **k: pytest.fail("a saved test was recomputed"))
    state = WorkflowExecutor(root).execute(draft, build_workflow_step_executor(root, draft))
    assert state.status == "completed" and (run / record["path"]).read_bytes() == saved
    row, _ = finding(entry)
    assert "method_version" not in row and "Method version" not in (run / "reports/wf.html").read_text()


def test_a_test_without_a_sentence_still_reports_its_numbers():
    from workbench.services.report_sources import test_table as named_test_table

    records = [{"test_id": "t_test:wage:sex", "test_type": "welch_t_test", "nobs": 50, "statistic": 2.5, "p_value": .02,
                "p_value_corrected": .02, "effect": {"difference": 1.5}, "group": group, "group_column": "region"}
               for group in ("north", "south")]
    table = named_test_table({"operation_id": "test.t_tests", "result": {"results": records}}, {})
    assert table["title"] == "T tests" and table["columns"][:3] == ["Test", "Variables", "Group"]
    assert table["rows"][0] == ["welch t test", "wage, sex", "region = north", 50, "difference 1.5", 2.5, .02, .02]
    refusal = {"operation_id": "test.causal_direction", "result": {"results": [{"status": "refused", "reason": "binary"}]}}
    assert named_test_table(refusal, {}) is None


def test_the_agent_is_told_how_many_conclusions_are_left_out():
    rows = [{"test_id": f"causal_direction:x{i}:y", "effect": {"conclusion": f"finding {i}"}} for i in range(20)]
    payload = {"result": {"operation_id": "test.causal_direction", "result": {"results": rows}}}
    public, _ = _public_operation_artifact_result("workflow_capability_result", payload)
    assert len(public["findings"]) == 16 and public["findings_omitted"] == 4 and "focus" in public["findings_next"]


def test_a_conclusion_is_withheld_with_the_protected_column_it_names(tmp_path):
    from tests.test_research_egress import egress_project
    from workbench.egress import guard_outgoing_messages

    def read(column):
        row = {"test_id": f"causal_direction:{column}:arm", "effect": {"conclusion": "arm drives it"}}
        payload = {"result": {"operation_id": "test.causal_direction", "source_columns": [column, "arm"],
                              "result": {"results": [row]}}}
        item, _ = _public_operation_artifact_result("workflow_capability_result", payload)
        messages = [{"role": "assistant", "tool_calls": [{"id": "a", "type": "function", "function": {
            "name": "inspect_operation_artifact", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "content": json.dumps({"ok": True, "output": {"result": item}})}]
        with egress_project(tmp_path):
            return guard_outgoing_messages(messages, base_url="https://remote.example/v1")[-1]["content"]

    assert "arm drives it" in read("income")
    assert "arm drives it" not in read("ssn")


def test_resamples_that_lose_a_nearly_constant_column_are_refused_through_the_named_test():
    noise = np.random.default_rng(1).laplace(size=300)
    nearly_constant = np.zeros(300)
    nearly_constant[:2] = 1.3, -2.1
    with pytest.raises(ValueError, match="cannot bootstrap the graph"):
        statistical_tests.run_named_statistical_test(
            pd.DataFrame({"x": nearly_constant, "y": noise}), family="causal_direction", analysis_columns=["x", "y"])


def test_a_report_includes_required_tests_on_derived_and_grouped_data(tmp_path):
    generator = np.random.default_rng(1)
    frame = pd.DataFrame({"a": generator.normal(size=80), "b": generator.normal(size=80), "arm": ["x", "y"] * 40})
    root, run_id, artifact = _source_project(tmp_path, frame)
    draft = _compile((run_id, artifact), frame, workflow_id="wf", steps=[
        workflow_step("subset", "data.subset", {"filters": [{"column": "a", "op": "gt", "value": -1}]}),
        dependent_step("means", "test.t_tests", ["subset"], {
            "input_mode": "frame", "source": {"from_step": "subset", "output": "produced_dataset"},
            "column_bindings": {"columns": ["b", "arm"]}, "options": {"group_column": "arm"}}),
        dependent_step("grouped", "test.correlations", ["subset"], {
            "input_mode": "frame", "column_bindings": {"columns": ["a", "b"]}, "options": {"by_group": "arm"}}),
        dependent_step("report", "report.compose", ["means", "grouped"], {"required_steps": ["means", "grouped"]})])
    state = WorkflowExecutor(root).execute(draft, build_workflow_step_executor(root, draft))
    assert state.status == "completed", {key: step.error for key, step in state.steps.items()}
    page = (root / "runs" / run_id / "reports/wf.html").read_text()
    for text in ("welch t test", "difference ", "pearson correlation", "arm = x", "arm = y"):
        assert text in page
