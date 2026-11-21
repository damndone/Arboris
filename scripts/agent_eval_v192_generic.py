"""Inspect the proposed A03 matched-task inventory offline."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from agent_eval.external import qrdata_fresh, qrdata_subset
from agent_eval.tasks import dev_tasks


# One question per frozen scenario, cycling the three question forms in frozen
# scenario order. Explicit IDs keep future inventory changes visible to review.
PROPOSED_DEV = (
    "cs_hetero.open", "cs_ovb.specific", "iv_valid.goal",
    "iv_weak.open", "panel_fe.specific", "did_2x2.goal",
    "did_staggered.open", "ts_spurious.specific", "ts_cointegrated.goal",
    "ts_garch.open", "count_overdispersed.specific", "binary_logit.goal",
    "cluster_rct.open", "lmm_repeated.specific", "missing_mar.goal",
    "leverage.open", "survival.specific", "quantile.goal",
    "collinear.open", "dirty_data.specific", "survey_mean.goal",
)


class CsvDigest:
    """Text sink for the exact UTF-8 output used by the frozen CSV writer."""

    def __init__(self):
        self.digest = hashlib.sha256()

    def write(self, text):
        self.digest.update(text.encode("utf-8"))
        return len(text)


def proposed_inventory():
    dev = {task.id: task for task in dev_tasks()}
    rows = []

    def add(suite, task, digest):
        rows.append({"suite": suite, "task": task.id, "prompt_sha256": hashlib.sha256(task.prompt.encode()).hexdigest(),
                     "csv_sha256": digest})

    for task_id in PROPOSED_DEV:
        task = dev[task_id]
        sink = CsvDigest()
        task.scenario.frame(task.seed).to_csv(sink, index=False)
        add("dev", task, sink.digest.hexdigest())
    by_path = {}
    qrdata = qrdata_subset() + qrdata_fresh()
    if len(qrdata) != 55 or len({task.id for task in qrdata}) != 55:
        raise ValueError("expected the frozen 55 unique QRData tasks")
    for task in qrdata:
        if task.data_path not in by_path:
            with task.data_path.open("rb") as source:
                by_path[task.data_path] = hashlib.file_digest(source, "sha256").hexdigest()
        add("qrdata", task, by_path[task.data_path])
    return rows


def runtime_policy():
    from workbench.native_containment.contracts import ResourceBudget
    from workbench.native_containment.policy import ContainmentPolicy

    return ContainmentPolicy(
        profile_id="darwin-seatbelt-experimental-v1", filesystem_mode="sealed_readonly",
        network_mode="disabled", process_mode="isolated", inherited_descriptors=False,
        dependency_tree_writable=False, environment_allowlist={"LANG": "C", "LC_ALL": "C"},
        locale="C", thread_count=1, budget=ResourceBudget(2000, 2000, 512 * 1024**2, 16, 100000, 100000),
        allow_weaker_fallback=False, resource_enforcement="observed_memory",
    )


def probe_runtime(executable):
    """Run the existing host canaries against this exact interpreter."""
    from workbench.native_containment.platform_darwin import DarwinCanaryHarness

    executable = Path(executable).resolve()
    policy = runtime_policy()
    harness = DarwinCanaryHarness(python_executable=str(executable), backend_executable="/usr/bin/sandbox-exec")
    result = harness.run(policy)
    return {"interpreter": str(executable), "policy_sha256": policy.content_digest,
            "status": result.status, "reason": result.reason_code,
            "assertions": {item.case_id: item.passed for item in result.assertions}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inventory", help="print proposed question and CSV hashes")
    probe = commands.add_parser("probe-runtime", help="run the existing Darwin host isolation checks")
    probe.add_argument("--python", type=Path, default=Path(sys.executable))
    args = parser.parse_args()
    if args.command == "inventory":
        print(json.dumps(proposed_inventory(), indent=2))
    else:
        result = probe_runtime(args.python)
        print(json.dumps(result, indent=2))
        sys.exit(0 if result["status"] == "supported" else 1)
