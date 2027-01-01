// How the interface names a run and a step's run: one rule for the graph, the map, the detail tabs, the Agent's
// focus, Tables and the version picker, so steps with the same title are told apart the same way everywhere.

import type { ForestViewModel, Head } from "../api/graphViewTypes";

/** The newest saved run; heads that carry no time keep the order they came in. */
export function latestRunId(heads: readonly Head[], among?: readonly string[]): string | null {
  let latest: Head | null = null;
  for (const head of heads) {
    if (among && !among.includes(head.runId)) continue;
    if (!latest || (head.createdAt ?? "") > (latest.createdAt ?? "")) latest = head;
  }
  return latest?.runId ?? null;
}

/** The run a step is read from: the one in view when it holds the step, else the newest that does. */
export function ownerRunOf(
  runs: readonly string[] | undefined, heads: readonly Head[], activeRunId: string | null | undefined,
): string | null {
  if (!runs?.length) return null;
  if (activeRunId && runs.includes(activeRunId)) return activeRunId;
  return latestRunId(heads, runs) ?? runs[runs.length - 1];
}

/** "Run 28a33714", and whether it is the newest one. */
export function runLabel(runId: string, heads: readonly Head[]): string {
  return `Run ${shortRunId(runId)}${heads.length > 1 && latestRunId(heads) === runId ? " · latest" : ""}`;
}

/** The graph's step for a run's own step id, which repeats in every run. */
export function savedStep(forest: ForestViewModel | null | undefined, runId: string, stepId: unknown) {
  return forest?.nodes.find((item) => item.opNodeId === stepId && item.runs.includes(runId));
}

/** A run's tables under the names the graph gives them: only the project knows which step made an input table. */
export function namedAsInGraph<T extends { node_id: string; label: string }>(
  tables: readonly T[], runId: string, forest: ForestViewModel | null | undefined,
): T[] {
  return tables.map((table) => ({ ...table, label: savedStep(forest, runId, table.node_id)?.title ?? table.label }));
}

/** What a saved request acts on. Step ids repeat in every run, so the run is always named. */
export function targetLabel(target: Record<string, unknown> | null | undefined, forest: ForestViewModel | null | undefined): string | null {
  const runId = target?.run_id;
  if (typeof runId !== "string" || !runId) return null;
  const node = savedStep(forest, runId, target?.node_ref);
  return [runLabel(runId, forest?.heads ?? []), node?.title].filter(Boolean).join(" · ");
}

/** The run behind a saved step, when the project holds more than one run to confuse it with. */
export function stepRunLabel(
  node: { runs?: readonly string[]; kind?: string; isDraft?: boolean } | null | undefined,
  forest: ForestViewModel | null | undefined, activeRunId: string | null | undefined,
): string | null {
  if (!node || node.isDraft || !forest || forest.heads.length < 2) return null;
  const owner = ownerRunOf(node.runs, forest.heads, activeRunId);
  return owner ? runLabel(owner, forest.heads) : null;
}

export function formatRelativeTime(iso: string | null): string {
  if (!iso) return "—";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "—";
  const delta = Date.now() - t;
  const s = Math.round(delta / 1000);
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.round(h / 24);
  return `${d}d ago`;
}

/** 20260525_210044_142101_055d5cbd → 055d5cbd, the part that is unique to the run. */
export function shortRunId(id: string): string {
  const tail = id.split("_").pop() ?? id;
  return tail.slice(0, 8);
}

export function statusClass(status: string | null): string {
  switch (status) {
    case "completed":
    case "ok":
      return "run-rail__pill run-rail__pill--ok";
    case "failed":
    case "error":
      return "run-rail__pill run-rail__pill--red";
    case "blocked":
      return "run-rail__pill run-rail__pill--warn";
    case "running":
      return "run-rail__pill run-rail__pill--info";
    default:
      return "run-rail__pill run-rail__pill--neutral";
  }
}
