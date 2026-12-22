"""Fixed retest panels: the only task sets whose live rounds can show that the Agent improved (rule of 2026-12-04).

v1.9.2 ran ten live rounds in two weeks on three questions, two of them the questions its fixes were written
against, through four new drivers that registered nothing and graded correct answers as ``incomplete_delivery``.
No result could be compared with v1.9.1. A live round now names one of these panels (``--panel``) and runs it
with the frozen runner and grader, or declares itself exploratory (``--exploratory-reason``). An exploratory
round can locate a defect; it never counts as progress, and every task it touched is reported as tuned.

A panel is complete when every task has a registered round under one ``--panel-round`` label:
``python3 scripts/agent_eval/retest_panels.py coverage <panel> <panel round>``.

Changing a panel is a user decision: ``scripts/lint_rules.py`` pins this file's SHA-256.

``qr-certified-ask`` (user decision 2026-12-17) holds the QR55 tasks whose reference answer two independent
implementations, in R and Python, reproduce under every standard reading of the question
(``evaluations/v1.9.2/qr55-certification``). The 26 others are ambiguous or not reproducible and are not run
again. Amendment 1 (user decision 2026-12-17) reads "x causes y" both as a direct edge and as a directed path,
which removed 222, 239 and 275; round qr-certified-ask-9bad446e4-20261217 ran the 33-task version. Amendment 2
(user decision 2026-12-18) reads an effect on a binary outcome with no named scale as a risk difference, a risk
ratio and an odds ratio, which removed 070; the rounds of 2026-12-17 on 30 tasks ran the version before it.
``qr55-ask`` stays defined so that earlier rounds remain readable.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Panel:
    suite: str
    mode: str
    tasks: tuple[str, ...]
    baseline: str
    cadence: str


QR55 = (
    "qrdata.006", "qrdata.007", "qrdata.008", "qrdata.009", "qrdata.014", "qrdata.027", "qrdata.028", "qrdata.031",
    "qrdata.032", "qrdata.033", "qrdata.054", "qrdata.068", "qrdata.070", "qrdata.079", "qrdata.103", "qrdata.104",
    "qrdata.106", "qrdata.108", "qrdata.109", "qrdata.110", "qrdata.116", "qrdata.122", "qrdata.171", "qrdata.193",
    "qrdata.222", "qrdata.224", "qrdata.226", "qrdata.239", "qrdata.248", "qrdata.275", "qrdata.281", "qrdata.283",
    "qrdata.309", "qrdata.312", "qrdata.316", "qrdata.319", "qrdata.322", "qrdata.323", "qrdata.327", "qrdata.343",
    "qrdata.349", "qrdata.351", "qrdata.352", "qrdata.354", "qrdata.355", "qrdata.356", "qrdata.360", "qrdata.364",
    "qrdata.368", "qrdata.374", "qrdata.380", "qrdata.381", "qrdata.390", "qrdata.397", "qrdata.403",
)

QR_CERTIFIED = (
    "qrdata.006", "qrdata.007", "qrdata.008", "qrdata.009", "qrdata.014", "qrdata.027", "qrdata.028", "qrdata.031",
    "qrdata.032", "qrdata.033", "qrdata.054", "qrdata.068", "qrdata.079", "qrdata.108", "qrdata.109", "qrdata.110",
    "qrdata.122", "qrdata.171", "qrdata.226", "qrdata.281", "qrdata.312", "qrdata.319", "qrdata.352", "qrdata.360",
    "qrdata.364", "qrdata.368", "qrdata.374", "qrdata.390", "qrdata.397",
)

DEV18 = (
    "binary_logit.open", "cluster_rct.open", "collinear.open", "count_overdispersed.open", "cs_hetero.open",
    "cs_ovb.open", "did_2x2.open", "did_staggered.open", "dirty_data.open", "iv_valid.open", "leverage.open",
    "lmm_repeated.open", "missing_mar.open", "panel_fe.open", "quantile.open", "survival.open",
    "ts_cointegrated.open", "ts_garch.open",
)

PANELS: dict[str, Panel] = {
    "qr55-ask": Panel(
        suite="external", mode="ask", tasks=QR55,
        baseline="v1.9.1 freeze de0dfba3 release sentinel, workbench-v1.9.1/local/agent-eval/"
                 "candidate-de0dfba3-qr55-20261120: 39/55 correct by grader v2, 26/226 tool calls refused",
        cadence="every wave of Agent changes; about 25 minutes on three lanes of the free NVIDIA route"),
    "qr-certified-ask": Panel(
        suite="external", mode="ask", tasks=QR_CERTIFIED,
        baseline="v1.9.1 round candidate-de0dfba3-qr55-20261120 rescored offline on these tasks: 26/29 by grader v2",
        cadence="every wave of Agent changes, in place of qr55-ask"),
    "dev18-ask": Panel(
        suite="dev", mode="ask", tasks=DEV18,
        baseline="none on the NVIDIA route yet: run once on the v1.9.1 freeze (eval-v191-frozen) first",
        cadence="each milestone; the 18 frozen pass^3 open cases, one per estimate-eligible scenario"),
    "dev18-auto": Panel(
        suite="dev", mode="auto", tasks=DEV18,
        baseline="none on the NVIDIA route yet: run once on the v1.9.1 freeze (eval-v191-frozen) first",
        cadence="each milestone, after dev18-ask"),
}


def check_panel_round(entry: dict, panel_name: str) -> str | None:
    """Why ``entry`` cannot be a round of ``panel_name``, or None when it can."""
    panel = PANELS.get(panel_name)
    if panel is None:
        return f"unknown panel {panel_name!r}; registered panels: {', '.join(sorted(PANELS))}"
    if entry.get("suite") != panel.suite or entry.get("mode") != panel.mode:
        return (f"panel {panel_name} runs suite {panel.suite} in mode {panel.mode}; "
                f"this round is suite {entry.get('suite')} in mode {entry.get('mode')}")
    extra = sorted(set(entry.get("tasks") or ()) - set(panel.tasks))
    if not entry.get("tasks") or extra:
        return f"panel {panel_name} does not contain {extra or 'an empty task list'}"
    return None


def _entries(registry: Path) -> list[dict]:
    if not registry.is_file():
        return []
    with registry.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def coverage(registry: Path, panel_name: str, panel_round: str) -> dict:
    """Which panel tasks the round labelled ``panel_round`` has registered, and which it has not."""
    panel = PANELS[panel_name]
    done = {task for entry in _entries(registry)
            if entry.get("panel") == panel_name and entry.get("panel_round") == panel_round
            for task in entry.get("tasks") or ()}
    products = sorted({json.dumps(entry.get("product_tree"), sort_keys=True) for entry in _entries(registry)
                       if entry.get("panel") == panel_name and entry.get("panel_round") == panel_round})
    return {"panel": panel_name, "panel_round": panel_round, "registered": sorted(done & set(panel.tasks)),
            "missing": sorted(set(panel.tasks) - done), "product_trees": len(products),
            "complete": done >= set(panel.tasks) and len(products) == 1}


def tuned_tasks(registry: Path) -> list[str]:
    """Tasks touched by exploratory rounds: report them apart from the panel score they could flatter."""
    return sorted({task for entry in _entries(registry) if entry.get("exploratory") for task in entry.get("tasks") or ()})


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "coverage":
        result = coverage(Path("local/agent-eval/ROUND_REGISTRY.jsonl"), sys.argv[2], sys.argv[3])
        print(json.dumps(result, indent=1))
        sys.exit(0 if result["complete"] else 1)
    if sys.argv[1:] == ["tuned"]:
        print("\n".join(tuned_tasks(Path("local/agent-eval/ROUND_REGISTRY.jsonl"))))
        sys.exit(0)
    print("usage: retest_panels.py coverage <panel> <panel round> | tuned", file=sys.stderr)
    sys.exit(2)
