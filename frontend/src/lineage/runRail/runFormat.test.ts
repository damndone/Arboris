import { describe, expect, it } from "vitest";
import type { ForestViewModel, Head, HeadSetNode } from "../api/graphViewTypes";
import { resolveTableRunScope } from "../../workbench/views/tableRunScope";
import { resolveFocus } from "../../workbench/agent/focus";
import { latestRunId, namedAsInGraph, ownerRunOf, runLabel, stepRunLabel, targetLabel } from "./runFormat";

const head = (runId: string, createdAt: string | null = null) => ({ runId, createdAt, rerunOf: null }) as Head;
const heads = [head("t_a", "2026-12-24T08:00:00Z"), head("t_c", "2026-12-24T10:00:00Z"), head("t_b", "2026-12-24T09:00:00Z")];
const step = (nodeKey: string, runs: string[], more = {}) =>
  ({ nodeKey, runs, title: "ols (primary)", kind: "model", ...more }) as unknown as HeadSetNode;

describe("ownerRunOf", () => {
  it("prefers the active head when it owns the node (shared/deduped node)", () => {
    expect(ownerRunOf(["run_a", "run_b", "run_c"], [], "run_c")).toBe("run_c");
    expect(ownerRunOf(["t_a", "t_b"], heads, "t_a")).toBe("t_a");
  });

  it("falls back to the newest owning run, whatever order the runs are listed in", () => {
    expect(ownerRunOf(["t_a", "t_b"], heads, "t_c")).toBe("t_b");
    expect(ownerRunOf(["t_b", "t_a"], heads, undefined)).toBe("t_b");
  });

  it("falls back to the last listed run when no head names one", () => {
    expect(ownerRunOf(["run_a", "run_b"], [], "run_x")).toBe("run_b");
  });

  it("has no owner when the node has no runs", () => {
    expect(ownerRunOf([], heads, "t_a")).toBeNull();
    expect(ownerRunOf(undefined, heads, "t_a")).toBeNull();
  });
});

describe("naming a run", () => {
  it("marks only the newest of several runs", () => {
    expect(latestRunId(heads)).toBe("t_c");
    expect(latestRunId([])).toBeNull();
    expect(runLabel("t_c", heads)).toBe("Run c · latest");
    expect(runLabel("t_a", heads)).toBe("Run a");
    expect(runLabel("t_a", [heads[0]])).toBe("Run a");
    expect(runLabel("20261224_080443_308809_28a33714", heads)).toBe("Run 28a33714");
  });

  it("stays quiet for a draft, a single run and a view without a project graph", () => {
    const forest = { heads, nodes: [] } as unknown as ForestViewModel;
    expect(stepRunLabel(step("m", ["t_a"]), forest, "t_a")).toBe("Run a");
    expect(stepRunLabel(step("m", ["t_a"], { isDraft: true }), forest, "t_a")).toBeNull();
    expect(stepRunLabel(step("m", ["t_a"]), { ...forest, heads: [heads[0]] }, "t_a")).toBeNull();
    expect(stepRunLabel(step("m", ["t_a"]), null, "t_a")).toBeNull();
    expect(stepRunLabel(null, forest, "t_a")).toBeNull();
  });

  it("gives same-named steps different names and every reader the same run", () => {
    const nodes = [step("m1", ["t_a", "t_b"]), step("m2", ["t_c"])];
    const forest = { heads, nodes, edges: [] } as unknown as ForestViewModel;
    for (const active of ["t_a", "t_b", "t_c"]) {
      const env = { projectRoot: "/p", activeRunId: active, forest };
      const targets = nodes.map((node) => resolveFocus({ kind: "node", id: node.nodeKey }, env));
      expect(new Set(targets.map((target) => target.label)).size).toBe(2);
      nodes.forEach((node, index) => {
        expect(targets[index].label).toBe(`${stepRunLabel(node, forest, active)} · ols (primary)`);
        expect(resolveTableRunScope({ forest, activeRunId: active, selectedKey: node.nodeKey, fallbackRunId: active }))
          .toEqual([targets[index].runId]);
      });
    }
  });
});

describe("targetLabel", () => {
  const forest = { heads, nodes: [step("m1", ["t_a"], { opNodeId: "model:ols_1" }), step("m2", ["t_c"], { opNodeId: "model:ols_1" })] } as unknown as ForestViewModel;

  it("tells apart requests on the same step id in different runs", () => {
    expect(targetLabel({ run_id: "t_a", node_ref: "model:ols_1" }, forest)).toBe("Run a · ols (primary)");
    expect(targetLabel({ run_id: "t_c", node_ref: "model:ols_1" }, forest)).toBe("Run c · latest · ols (primary)");
  });

  it("still names the run when the step or the graph is unknown", () => {
    expect(targetLabel({ run_id: "t_a", node_ref: "gone" }, forest)).toBe("Run a");
    expect(targetLabel({ run_id: "t_a" }, null)).toBe("Run a");
    expect(targetLabel({ dataset_id: "d" }, forest)).toBeNull();
    expect(targetLabel(undefined, forest)).toBeNull();
  });
});

it("names a run's tables as the graph does, and keeps the run's own name for one the graph does not hold", () => {
  const forest = { heads, nodes: [step("d1", ["t_a"], { opNodeId: "stage:raw", title: "Dedupe data" }),
    step("d2", ["t_b"], { opNodeId: "stage:raw", title: "Raw input data" })] } as unknown as ForestViewModel;
  const tables = [{ node_id: "stage:raw", label: "Raw input data" }, { node_id: "stage:cleaned", label: "Cleaned data" }];
  expect(namedAsInGraph(tables, "t_a", forest).map(({ label }) => label)).toEqual(["Dedupe data", "Cleaned data"]);
  expect(namedAsInGraph(tables, "t_b", forest)).toEqual(tables);
  expect(namedAsInGraph(tables, "t_a", null)).toEqual(tables);
});
