import json

import pytest

from agent_eval_v192_replay_policy import check_replay_policy


def project(path):
    (path / "workbench").mkdir(parents=True)
    (path / "project.yaml").write_text("name: fixture")
    return path


def test_matching_data_with_dropped_project_policy_cannot_count(tmp_path):
    source, replay = (project(tmp_path / name) for name in ("source", "replay"))
    for root in (source, replay):
        (root / "iv.csv").write_bytes(b"education,log_wage\n12,3\n")
    rules = {"deny": [{"class": "external"}, {"class": "high"}]}
    (source / "workbench/agent-permissions.json").write_text(json.dumps(rules))
    with pytest.raises(ValueError, match="permissions"):
        check_replay_policy(source, replay)
    assert not check_replay_policy(source, replay, purpose="default-demo")["counts_as_same_policy"]
    (replay / "workbench/agent-permissions.json").write_text(json.dumps(rules, indent=4))
    assert check_replay_policy(source, replay)["counts_as_same_policy"]
    with pytest.raises(ValueError, match="default"):
        check_replay_policy(source, replay, purpose="default-demo")


def test_changed_egress_or_missing_project_fails_closed(tmp_path):
    source, replay = (project(tmp_path / name) for name in ("source", "replay"))
    assert check_replay_policy(source, replay)["counts_as_same_policy"]
    rules = replay / "workbench/egress/policy.json"
    rules.parent.mkdir()
    rules.write_text(json.dumps({"version":1,"columns":{"education":"restricted"}}))
    with pytest.raises(ValueError, match="egress"):
        check_replay_policy(source, replay)
    with pytest.raises(ValueError, match="project"):
        check_replay_policy(source, tmp_path / "missing")


def test_public_replay_checks_policy_before_seed_or_provider(tmp_path, monkeypatch):
    from agent_eval.tasks import dev_tasks
    import agent_eval_run
    from agent_eval_v192_ask_drill import DENY, replay

    task = dev_tasks()[0]
    source = tmp_path / "source"
    prior = project(source / "original" / "project")
    (prior / "workbench/agent-permissions.json").write_text(json.dumps(DENY))
    egress = prior / "workbench/egress/policy.json"
    egress.parent.mkdir()
    egress.write_text(json.dumps({"columns": {"education": "restricted"}}))
    name = task.id + ".r1"
    record = dict(name=name, task_id=task.id, repeat=1, suite="dev", scenario=task.scenario.id,
                  variant=task.variant, language=task.language, mode="ask", prompt=task.prompt, seed=task.seed,
                  seed_model=task.seed_model, transport="headless")
    (prior.parent / "record.json").write_text(json.dumps(record))
    plan = {"source_root": str(source), "positions": [{"name": name, "task_id": task.id, "seed": task.seed,
                                                     "record_directory": "original", "csv": "unused.csv"}]}
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(agent_eval_run, "_seed", lambda *args: pytest.fail("must stop before seed"))
    with pytest.raises(ValueError, match="egress"):
        replay(plan, out, tmp_path)
