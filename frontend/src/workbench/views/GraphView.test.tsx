// frontend/src/workbench/views/GraphView.test.tsx
import { expectNoTestId, expectTestId, expectText } from "../../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GraphView } from "./GraphView";
import { LineageContext, type LineageContextValue } from "../../lineage/LineageContext";
import { adaptRunGraph } from "../../lineage/api/graphAdapter";
import type { GraphResponse, LineageNode } from "../../lineage/types";

function node(overrides: Partial<LineageNode>): LineageNode {
  return {
    id: "node",
    kind: "variable",
    display_label: "Node",
    summary: null,
    created_at: "",
    parent_stage_id: null,
    branch_id: "main",
    trust: "ok",
    trust_reason: null,
    archived: false,
    payload_ref: null,
    decision_points: [],
    annotations: [],
    stage: null,
    node_hash: null,
    ...overrides,
  };
}

function rawGraph(overrides: Partial<GraphResponse> = {}): GraphResponse {
  return {
    schema_version: 2,
    run_id: "r1",
    legacy: false,
    stats: { node_count: 1, edge_count: 0, leaf_count: 1, has_dp_count: 0 },
    nodes: {
      "stage:raw": node({
        id: "stage:raw",
        kind: "dataset_stage",
        display_label: "Raw",
        summary: "Raw: 10 rows × 2 cols",
      }),
    },
    edges: {},
    branches: {},
    ...overrides,
  };
}

function makeCtx(
  raw: GraphResponse,
  selectedKey: string | null = null,
  select: (k: string | null) => void = vi.fn(),
): LineageContextValue {
  return { model: adaptRunGraph(raw), selectedKey, select };
}

function renderWithCtx(value: LineageContextValue) {
  return render(
    <MemoryRouter>
      <LineageContext.Provider value={value}>
        <GraphView />
      </LineageContext.Provider>
    </MemoryRouter>,
  );
}

describe("GraphView", () => {
  it("mounts the canvas when context has a non-legacy model", () => {
    renderWithCtx(makeCtx(rawGraph()));
    expectTestId("graph-workbench");
    // Canvas's lineage-root mounts and dagre lays out at least one node.
    expectText("Raw");
  });

  it("legacy model → shows legacy banner, NOT the workbench layout", () => {
    renderWithCtx(makeCtx(rawGraph({ legacy: true })));
    expectTestId("legacy-banner");
    expectNoTestId("graph-workbench");
    expectText(/no lineage data for this run/i);
  });

  // V1.5.2 P8 — DetailDrawer was hoisted from GraphView to
  // WorkbenchShell per plan §2. Drawer-mount scenarios live in
  // `workbench/WorkbenchRouteContainer.test.tsx` now (search for
  // "P8 hoisted from GraphView" in that file).

  it("clicking a node calls select(nodeId) from context", () => {
    const select = vi.fn();
    renderWithCtx(makeCtx(rawGraph(), null, select));
    fireEvent.click(screen.getByText("Raw"));
    expect(select).toHaveBeenCalledWith("stage:raw");
  });

  it("throws if mounted outside LineageContext provider", () => {
    // useLineage() throws — assert the consumer's error surfaces. React
    // logs the error to console.error, which we silence so test output
    // stays clean.
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(() => render(<GraphView />)).toThrow(/useLineage/);
    errSpy.mockRestore();
  });

  it("cross-run leak: bare GraphView with stale selectedKey still renders the canvas", () => {
    // V1.5.2 P8 — drawer suppression on stale selectedKey moved to
    // WorkbenchRouteContainer.test.tsx (the drawer now lives at
    // container level, not inside GraphView). The remaining
    // assertion here is that GraphView itself doesn't crash or
    // suppress canvas rendering when selectedKey is stale.
    renderWithCtx(makeCtx(rawGraph(), "stage:ghost"));
    expectText("Raw");
    // Drawer is no longer GraphView's responsibility — assertion lives
    // at the container level in workbench/WorkbenchRouteContainer.test.tsx.
  });

  // V1.5.2 P8 — ⌘J / Escape moved from GraphView's useGraphKeyboard
  // call to WorkbenchShell. The selection-scoped scenarios live in
  // `workbench/WorkbenchRouteContainer.test.tsx` under "P8 hoisted
  // from GraphView".

  describe("T6.12 legacy stage hint", () => {
    beforeEach(() => {
      // REV-3 P2: dismissal now persists in sessionStorage keyed by runId.
      // Clear between tests so prior dismissals don't leak across cases.
      sessionStorage.clear();
    });


    function v2RawGraph(stages: Array<"source" | undefined>) {
      // v2 disk graphs come through the adapter with stage="unknown" when
      // omitted. Build a fixture that lets us control the unknown ratio.
      const fixture = rawGraph();
      const baseNode = fixture.nodes["stage:raw"];
      fixture.nodes = {} as typeof fixture.nodes;
      stages.forEach((stage, i) => {
        const id = `n${i}`;
        const next = { ...baseNode, id, display_label: id } as typeof baseNode;
        if (stage !== undefined) {
          (next as unknown as { stage?: string }).stage = stage;
        } else {
          delete (next as unknown as { stage?: string }).stage;
        }
        (fixture.nodes as Record<string, typeof baseNode>)[id] = next;
      });
      fixture.schema_version = stages.some((s) => s !== undefined) ? 3 : 2;
      return fixture;
    }

    it("shows hint when ≥50% of nodes have stage='unknown' (DoD: 80% case)", () => {
      // 4 nodes, 4 unknown (no stage field on v2) = 100% > 50%.
      renderWithCtx(makeCtx(v2RawGraph([undefined, undefined, undefined, undefined])));
      expectTestId("legacy-stage-hint");
      expectText(/run predates stage tagging/i);
    });

    it("does NOT show hint when 0% unknown (DoD: 0% case)", () => {
      // 4 nodes, all stage='source' → ratio 0%.
      renderWithCtx(
        makeCtx(v2RawGraph(["source", "source", "source", "source"])),
      );
      expectNoTestId("legacy-stage-hint");
    });

    it("does NOT show hint when exactly 49% unknown (just below threshold)", () => {
      // 100 nodes, 49 unknown.
      const stages: Array<"source" | undefined> = [
        ...Array(49).fill(undefined),
        ...Array(51).fill("source"),
      ];
      renderWithCtx(makeCtx(v2RawGraph(stages)));
      expectNoTestId("legacy-stage-hint");
    });

    it("shows hint at exactly 50% (boundary inclusive)", () => {
      const stages: Array<"source" | undefined> = [
        ...Array(2).fill(undefined),
        ...Array(2).fill("source"),
      ];
      renderWithCtx(makeCtx(v2RawGraph(stages)));
      expectTestId("legacy-stage-hint");
    });

    it("Dismiss button hides the banner for the rest of the session", () => {
      renderWithCtx(makeCtx(v2RawGraph([undefined, undefined])));
      expectTestId("legacy-stage-hint");
      fireEvent.click(
        screen.getByRole("button", { name: /dismiss legacy stage hint/i }),
      );
      expectNoTestId("legacy-stage-hint");
    });

    it("Dismissal persists across remount within the same session [REV-3 P2]", () => {
      // Spec §19.4 "dismissible per session" — leaving the Lineage tab and
      // returning must not resurrect the banner. We model the tab-leave as
      // an unmount/remount of the workbench with the same runId.
      const fixture = v2RawGraph([undefined, undefined]);
      const { unmount } = renderWithCtx(makeCtx(fixture));
      fireEvent.click(
        screen.getByRole("button", { name: /dismiss legacy stage hint/i }),
      );
      unmount();
      renderWithCtx(makeCtx(fixture));
      expectNoTestId("legacy-stage-hint");
    });

    it("Dismissal is scoped per runId — other runs still show the banner [REV-3 P2]", () => {
      const fixtureA = v2RawGraph([undefined, undefined]);
      fixtureA.run_id = "run-A";
      const fixtureB = v2RawGraph([undefined, undefined]);
      fixtureB.run_id = "run-B";

      const { unmount } = renderWithCtx(makeCtx(fixtureA));
      fireEvent.click(
        screen.getByRole("button", { name: /dismiss legacy stage hint/i }),
      );
      unmount();

      // Different runId → banner re-appears, dismissal did not leak.
      renderWithCtx(makeCtx(fixtureB));
      expectTestId("legacy-stage-hint");
    });

    it("legacy banner takes priority — model.legacy=true still shows LegacyBanner only", () => {
      renderWithCtx(makeCtx(rawGraph({ legacy: true })));
      expectTestId("legacy-banner");
      expectNoTestId("legacy-stage-hint");
    });

    it("F8: migrates a V1.5.0 `lineage:` dismissal into the `workbench:` namespace", () => {
      // A user dismissed the hint under V1.5.0, which wrote the old key.
      const fixture = v2RawGraph([undefined, undefined]);
      fixture.run_id = "run-migrate";
      sessionStorage.setItem(
        "lineage:legacy-hint-dismissed:run-migrate",
        "1",
      );

      renderWithCtx(makeCtx(fixture));

      // Hint stays dismissed (not resurrected) …
      expectNoTestId("legacy-stage-hint");
      // … and the value migrated forward to the unified namespace,
      // with the stale key removed.
      expect(
        sessionStorage.getItem("workbench:legacy-hint-dismissed:run-migrate"),
      ).toBe("1");
      expect(
        sessionStorage.getItem("lineage:legacy-hint-dismissed:run-migrate"),
      ).toBeNull();
    });
  });

  // V1.5.2 P8 — REV-3 H1 / S1 scenarios + "⌘J with no selection"
  // moved to `workbench/WorkbenchRouteContainer.test.tsx` because
  // RawJsonModal mounting + ⌘J keyboard handler are now owned by
  // WorkbenchShell per plan §2.
});
