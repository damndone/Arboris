"""One registered public QRData position on the existing host and recovery journal."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

from agent_eval.budget import BudgetStop
from agent_eval.recovery import RecoveryGuard, RecoveryJournal, canonical, file_sha, sha, tape_rows

NAME = "qrdata.368.r1"
TASK_ID = "qrdata.368"
FROZEN_SHA = "de0dfba3bf3b3c4f92ffa75a43444e5decc4da98"
ROOT = Path(__file__).resolve().parents[2]
FROZEN = ROOT.parent / "eval-v191-frozen"
ROUND_PARENT = ROOT.parent / "workbench-v1.9.2/local/agent-eval"
SOURCE = (ROOT.parent / "workbench-v1.9.1/local/agent-eval/candidate-de0dfba3-qr55-20261120"
          / "qr55/qrdata40/ask" / TASK_ID / "tasks" / NAME)


class QRJournal(RecoveryJournal):
    schema = "public-qr-single-ask/v1"
    position_limits = {NAME: 8}
    minimum_interval = 75

    @staticmethod
    def _open(state, name):
        RecoveryJournal._open(state, name)
        if state["source_kind"] == "nvidia_free":
            scope = state["scope"]
            from agent_eval_v192_ask_drill import check_checkout
            check_checkout(ROOT, scope["plan"]["git_head"])
            receipt = Path(scope["approval_path"])
            if (file_sha(receipt) != scope["approval_sha256"] or time.time() >= scope["expires_epoch"]
                    or os.path.lexists(scope["plan"]["stop_file"])):
                raise BudgetStop("public QR approval expired, changed or stopped")


class QRGuard(RecoveryGuard):
    pace_before_adapter = True

    async def wait_for_request_slot(self, abort_event=None):
        await super().wait_for_request_slot(abort_event)
        if self.remaining:
            return
        state = self.journal.state
        self.journal.require_capacity(state, self.name)
        due = max(state["last_send"] + self.journal.minimum_interval, state["not_before"])
        while (delay := due - time.time()) > 0:
            if abort_event and abort_event.is_set():
                raise BudgetStop("cancelled before public QR admission")
            await asyncio.sleep(min(1, delay))

    @staticmethod
    def _check_checkpoint(journal):
        if type(journal) is not QRJournal:
            raise ValueError("public QR guard requires its registered journal")

    def __init__(self, journal, config):
        super().__init__(journal, NAME, config)
        # Completed actions are read from the original session. Only an interrupted
        # provider stage may replay its one identified receipt on the same command.
        self.remaining = 0
        self.unsent_digest = None

    def previous_response(self, body):
        if self.unsent_digest is not None:
            if sha(body) != self.unsent_digest:
                self.journal.block("unsent_request_changed", NAME)
                raise BudgetStop("recovered command changed its previously admitted request")
            self.unsent_digest = None
        return super().previous_response(body)

    def restore_receipt(self, key):
        rows = [r for r in tape_rows(self.directory) if r["budget_reservation"] == key]
        if len(rows) != 1:
            self.journal.block("ambiguous_provider_receipt", NAME, key)
            raise BudgetStop("provider stage lacks its unique settled receipt")
        self.previous, self.remaining = iter(rows), 1


def plan(root, candidate):
    from agent_eval.external import qrdata_subset
    from agent_eval_v192_ask_drill import check_checkout
    from agent_eval_v192_replay_policy import project_policy
    task = next(t for t in qrdata_subset() if t.id == TASK_ID)
    old = json.loads((SOURCE / "record.json").read_bytes())
    dataset = SOURCE / "billboard_impact.csv"
    csv_sha = file_sha(dataset)
    prompt_sha = sha(task.prompt.encode())
    if (old["prompt"] != task.prompt or old["answer"] != task.answer or file_sha(task.data_path) != csv_sha
            or csv_sha != "fc1e2e8ab3e95d6944a96c609b8e373b8569e4677d63bbdc315421702e1a4f3a"
            or prompt_sha != "874dabf1ed8fbfc4bce4e8c0e47544630b21c25d5d4c8a71048def4ac47b8bd9"
            or old["seed_model"] != {"mode": "import", "model_type": "auto", "y": "", "x": ""}):
        raise ValueError("registered public question, import or source changed")
    check_checkout(ROOT, candidate)
    check_checkout(FROZEN, FROZEN_SHA)
    expected = ROUND_PARENT / ("v192-a02-qr368-" + candidate[:12] + "-01")
    if root != expected or root.resolve() != expected:
        raise ValueError("unregistered public QR round root")
    if shutil.disk_usage(root.parent).free < (5 << 30) + (30 << 20):
        raise ValueError("projected QR growth would cross the storage floor")
    policy = project_policy(SOURCE / "project")
    if (policy["permissions"] != {"source": "default", "sha256": "de536448ec47b35169642a5069a01856456f2a8c5d5d0e147aaea9ffe6997195"}
            or policy["egress"] != {"source": "default", "sha256": "2c299401fe61ecdf039e9aac344f8ff1b949cb0bd3f64abde024d958589e3cb4"}):
        raise ValueError("registered QR source policies must be the original defaults")
    return {"git_head": candidate, "position": NAME, "root": str(root), "prompt_sha256": prompt_sha,
            "input_sha256": csv_sha, "original_record_sha256": file_sha(SOURCE/"record.json"),
            "policy": policy, "mode": "ask", "execution_policy": "proposal_only", "grader": FROZEN_SHA,
            "grader_sha256": file_sha(FROZEN/"scripts/agent_eval_grade.py"), "max_requests": 8,
            "driver_sha256": file_sha(ROOT/"scripts/agent_eval_v192_recover.py"),
            "worker_sha256": file_sha(ROOT/"scripts/agent_eval/public_qr_turns.py"),
            "profile_sha256": file_sha(Path(__file__)), "recovery_sha256": file_sha(ROOT/"scripts/agent_eval/recovery.py"),
            "recorder_sha256": file_sha(ROOT/"scripts/agent_eval/recorder.py"),
            "concurrency": 1, "min_interval_s": 75, "stop_on_unknown_usage": True, "paid_budget": 0,
            "provider": "nvidia/nemotron-3-ultra-550b-a55b", "stop_file": str(root.with_suffix(".STOP"))}


def approval(bound, path, api_key):
    if path is None or not path.is_file():
        raise ValueError("public QR needs an explicit position-bound authorization")
    doc = json.loads(path.read_bytes())
    salt = doc.get("account_salt", "")
    if not isinstance(salt, str) or not re.fullmatch("[0-9a-f]{64}", salt):
        raise ValueError("public QR authorization has no valid account binding")
    account = hmac.new(api_key.encode(), salt.encode(), "sha256").hexdigest()
    expires = doc.get("expires_epoch")
    if (doc.get("schema") != "qr368-approval/v1" or doc.get("decision") != "approve"
            or not str(doc.get("approval_ref") or "").strip() or doc.get("position") != NAME
            or doc.get("candidate") != bound["git_head"] or doc.get("scope_sha256") != sha(canonical(bound))
            or not hmac.compare_digest(doc.get("account_hmac", ""), account)
            or type(expires) not in (int, float) or not time.time() < expires < float("inf")
            or os.path.lexists(bound["stop_file"])):
        raise ValueError("unauthorized public QR position or expired authorization")
    return {"plan": bound, "approval_path": str(path.resolve()), "approval_sha256": file_sha(path), "expires_epoch": expires}


def grade(directory):
    from agent_eval_v192_ask_drill import check_checkout
    check_checkout(FROZEN, FROZEN_SHA)
    code = ("import json,sys;from pathlib import Path;from agent_eval_grade import grade_task;"
            "print(json.dumps(grade_task(Path(sys.argv[1]),grader='v2')))")
    raw = subprocess.check_output([sys.executable, "-c", code, str(directory)], cwd=FROZEN,
                                  env={**os.environ, "PYTHONPATH": "backend:scripts"}, text=True)
    score = json.loads(raw)
    if (score.get("task"), score.get("source"), score.get("suite")) != (NAME, "qrdata", "external"):
        raise ValueError("frozen external scorer returned a foreign position")
    return score
