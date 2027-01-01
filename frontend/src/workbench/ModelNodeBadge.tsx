// frontend/src/workbench/ModelNodeBadge.tsx
//
// Name the run the way the rest of the interface does; keep exact provenance in an expandable Source.

import { shortRunId } from "../lineage/runRail/runFormat";

export function ModelNodeBadge({
  runId,
  nodeHash,
  role,
}: {
  runId: string;
  nodeHash: string;
  role: "source" | "rerun";
}) {
  return (
    <div
      data-testid="model-node-badge"
      data-role={role}
      style={{
        display: "inline-flex",
        gap: 4,
        alignItems: "center",
        fontSize: 10,
        fontFamily: "var(--font-mono)",
        color: "var(--label-tertiary)",
      }}
    >
      <span>Run {shortRunId(runId)}</span>
      <span aria-hidden>·</span>
      <span>{role}</span>
      <details onClick={event => event.stopPropagation()}><summary>Source</summary><div>Run: {runId}</div><div>Content: {nodeHash}</div></details>
    </div>
  );
}
