"""Inspect the proposed A03 matched-task inventory offline."""
import argparse
import hashlib
import json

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inventory"])
    parser.parse_args()
    print(json.dumps(proposed_inventory(), indent=2))
