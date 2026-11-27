from pathlib import Path
import socket
import subprocess

import pytest

from agent_eval_v192_ask_drill import check_checkout, deny_network, worker_env


def test_wrong_product_or_dirty_checkout_is_rejected(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
    git("init", "-q")
    (tmp_path / "product").write_text("original")
    git("add", "product")
    git("-c", "user.email=test@example.invalid", "-c", "user.name=test", "commit", "-qm", "product")
    sha = git("rev-parse", "HEAD")
    assert check_checkout(tmp_path, sha) == sha
    with pytest.raises(ValueError):
        check_checkout(tmp_path, "0"*40)
    (tmp_path / "product").write_text("different")
    with pytest.raises(ValueError):
        check_checkout(tmp_path, sha)


def test_worker_uses_only_fixture_provider_and_disallows_internet(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKBENCH_LLM_API_KEY", "sensitive")
    monkeypatch.setenv("OTHER_SECRET", "sensitive")
    env = worker_env(tmp_path)
    assert "sensitive" not in env.values()
    assert Path(env["WORKBENCH_LLM_CONFIG_PATH"]).is_relative_to(tmp_path)
    with pytest.raises(PermissionError):
        deny_network("socket.__new__", (None, socket.AF_INET, socket.SOCK_STREAM, 0))
    with pytest.raises(PermissionError):
        deny_network("socket.getaddrinfo", ("example.invalid", 443, 0, 0, 0))
    deny_network("socket.__new__", (None, socket.AF_UNIX, socket.SOCK_STREAM, 0))
