"""Offline A03 plan must bind the same questions and CSV bytes for both arms."""
import hashlib

from agent_eval.external import qrdata_fresh, qrdata_subset
from agent_eval.tasks import dev_tasks
from agent_eval_v192_generic import proposed_inventory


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
