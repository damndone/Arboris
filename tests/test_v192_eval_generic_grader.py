"""Consumer probes of the frozen v2 grader with synthetic generic-agent receipts."""
import json
import hashlib

from agent_eval_grade import grade_task
from agent_eval.external import qrdata_fresh, qrdata_subset
from agent_eval.tasks import dev_tasks
from agent_eval_v192_generic import proposed_inventory


def test_frozen_grader_consumes_generic_final_answer_but_needs_model_artifacts(tmp_path):
    prompt = "Report the Euclidean norm."
    value = 14**0.5
    reply = f"FINAL ANSWER: {value:.6f}"
    conversation = {"turns": [{"reply": reply}], "wall_s": 1, "completed_marker": True, "stop_reason": "answer",
                    "user_actions": 0, "nudges": 0, "confirmations": [], "entries": []}
    record = {"suite": "external", "status": "ran", "source": "qrdata", "prompt": prompt,
              "answer": str(value), "question_type": "numerical", "conversation": conversation}
    path = tmp_path / "record.json"
    def score():
        path.write_text(json.dumps(record))
        return grade_task(tmp_path, grader="v2")

    assert score()["correct"]
    assert score()["unsupported_numbers"]
    conversation["entries"].append({"entry_type": "message",
                                   "payload": {"role": "tool", "content": json.dumps({"value": value})}})
    assert not score()["unsupported_numbers"]
    conversation["turns"][0]["reply"] = "FINAL ANSWER: 16.875"
    assert not score()["correct"]
    assert score()["unsupported_numbers"]
    record.update(suite="dev", scenario="cs_hetero", variant="open", project_root=str(tmp_path), seed_run_id="synthetic")
    from agent_eval.dgps import SCENARIOS
    from scipy.stats import linregress

    scenario = SCENARIOS["cs_hetero"]
    estimate = linregress([1, 2, 3], [i * scenario.truth for i in (1, 2, 3)]).slope
    conversation["entries"][0]["payload"]["content"] = json.dumps({
        "model_type": "ols", "y": scenario.outcome, "term": scenario.main_term, "estimate": estimate})
    conversation["turns"][0]["reply"] = f"The OLS slope is {estimate:.6f}."
    dev = score()
    assert not dev["unsupported_numbers"]
    assert dev["estimate"]["best"] is None
    assert dev["estimate"]["recovered"] is False
    assert dev["models_estimated"] == 0
    assert not dev["appropriate_family_used"]
    assert not dev["operations_executed"]


def test_proposed_plan_binds_all_inputs_without_grader_metadata(tmp_path):
    rows = proposed_inventory()
    assert len(rows) == len({row["task"] for row in rows}) == 76
    dev, external = rows[:21], rows[21:]
    tasks = {task.id: task for task in dev_tasks()}
    assert len({tasks[row["task"]].scenario.id for row in dev}) == 21
    for variant in ("open", "specific", "goal"):
        assert sum(tasks[row["task"]].variant == variant for row in dev) == 7
    for row in dev:
        task = tasks[row["task"]]
        path = tmp_path / "fixture.csv"
        task.scenario.frame(task.seed).to_csv(path, index=False)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row["csv_sha256"]
    frozen = qrdata_subset() + qrdata_fresh()
    assert [row["task"] for row in external] == [t.id for t in frozen]
    for row, task in zip(external, frozen, strict=True):
        assert row["csv_sha256"] == hashlib.sha256(task.data_path.read_bytes()).hexdigest()
    for row, task in zip(rows, [*(tasks[r["task"]] for r in dev), *frozen], strict=True):
        assert set(row) == {"suite", "task", "prompt_sha256", "csv_sha256"}
        assert row["prompt_sha256"] == hashlib.sha256(task.prompt.encode()).hexdigest()


def test_runtime_probe_reports_unsupported_without_starting_any_model(tmp_path):
    from agent_eval_v192_generic import probe_runtime

    report = probe_runtime(tmp_path / "missing-python")
    assert report["status"] == "unsupported"
    assert report["reason"] in {"NATIVE_CONTAINMENT_INTERPRETER_UNAVAILABLE", "NATIVE_CONTAINMENT_HOST_UNSUPPORTED",
                                 "NATIVE_CONTAINMENT_BACKEND_UNAVAILABLE"}
    assert report["assertions"] == {}


def test_science_acceptance_uses_original_python_budget_and_sole_approved_tree():
    from agent_eval_v192_generic import runtime_policy
    from agent_eval_v192_science import SITE, PYTHON, CHECKS

    assert runtime_policy().content_digest == "ff562846046d1c322393ca29d5038f6f85ffd30a001e28aadbfd9d476a54154d"
    assert str(PYTHON) == "/usr/bin/python3"
    assert SITE.parts[-3:] == ("local", "a03-runtime-cp39-20261121", "site")
    assert set(CHECKS) == {"numpy", "scipy", "pandas", "statsmodels", "sklearn"}
