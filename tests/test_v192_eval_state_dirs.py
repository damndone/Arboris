"""Exercise evaluation workers with a synthetic home and no Internet sockets."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("mode", ["replay", "seeded", "pressure"])
def test_eval_state_stays_inside_output(tmp_path, mode):
    home = tmp_path / "home"
    recovery = home / ".config/econometrics-workbench/agent-recovery"
    recovery.mkdir(parents=True)
    sentinel = recovery / "foreign.json"
    sentinel.write_text("invalid synthetic registration")
    before = {path: path.stat().st_mtime_ns for path in home.rglob("*")}
    run = tmp_path / "run"
    run.mkdir()
    root = Path(__file__).resolve().parents[1]
    env = {"HOME": str(home), "PATH": os.defpath, "LC_ALL": "en_US.UTF-8",
           "PYTHONPATH": os.pathsep.join(str(root / p) for p in ("scripts", "backend", "."))}
    for attempt in range(2):
        subprocess.run([sys.executable, "-B", __file__, mode, str(run), str(attempt)], env=env, check=True)
    assert before == {path: path.stat().st_mtime_ns for path in home.rglob("*")}
    assert sentinel.read_text() == "invalid synthetic registration"


def probe(mode, run, attempt):
    from agent_eval_v192_ask_drill import deny_network, worker_env
    from unittest.mock import patch

    network_events = []

    def forbid_network(event, args):
        try:
            deny_network(event, args)
        except PermissionError:
            network_events.append(event)
            raise

    sys.addaudithook(forbid_network)
    if mode == "pressure":
        from scripts.agent_eval.offline_pressure import Pressure
        # Each child and reconnection inherits the same environment of the pressure owner.
        if not attempt:
            env = Pressure(run, 4096).env
            (run / "child-env.json").write_text(json.dumps(env))
        os.environ.update(json.loads((run / "child-env.json").read_text()))
    elif mode == "replay":
        os.environ.update(worker_env(run))

    from agent_eval_run import TestClient, app
    from workbench.agent.startup_recovery import RecoveryProjectCatalog
    from workbench.egress import audit_path, egress_project, guard_outgoing_messages

    def inspect(client, project, *args, **kwargs):
        assert client.get("/health").status_code == 200
        assert app.state.agent_startup_recovery == []
        assert app.state.domain_memory_runtime.base_dir == run / "domain-memory"
        catalog = RecoveryProjectCatalog()
        assert catalog.directory.parent == run
        catalog.remember(project)
        assert [entry["canonical_path"] for entry in catalog.projects()] == [str(project)]
        for scope in (None, project):
            with egress_project(scope):
                guard_outgoing_messages([], base_url="https://offline.invalid")
            path = audit_path(scope)
            expected = (project / "workbench/egress/audit.jsonl" if scope else run / "egress-audit/egress_audit.jsonl")
            assert path == expected
            assert json.loads(path.read_text().splitlines()[-1])["project_root"] == (str(scope) if scope else None)
        return {"turns": []}

    if mode == "seeded":
        from types import SimpleNamespace
        from agent_eval_v192_recover import seeded_conversation
        seed = run / "seed"
        data = run / "input.csv"
        data.write_text("x\n1\n")
        # Production resumes in a new generation; exercise its setup once, then reopen the same run.
        if not attempt:
            task = SimpleNamespace(id="test", scenario=SimpleNamespace(id="test"), variant="test",
                                   language="zh", prompt="test", seed_model={})
            with patch("agent_eval_run._seed", return_value="seed"), patch("agent_eval.runner.run_conversation", inspect):
                seeded_conversation(task, data, {"mode": "ask"}, run, seed)
            state_keys = ("WORKBENCH_DOMAIN_MEMORY_ROOT", "WORKBENCH_AGENT_RECOVERY_DIR", "WORKBENCH_EGRESS_AUDIT_DIR")
            (run / "state-env.json").write_text(json.dumps({key: os.environ[key] for key in state_keys}))
        else:
            os.environ.update(json.loads((run / "state-env.json").read_text()))
            with TestClient(app, base_url="http://127.0.0.1") as client:
                inspect(client, run / "project")
    else:
        project = run / "project"
        project.mkdir(exist_ok=True)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            inspect(client, project)
    assert network_events == []


if __name__ == "__main__":
    probe(sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]))
