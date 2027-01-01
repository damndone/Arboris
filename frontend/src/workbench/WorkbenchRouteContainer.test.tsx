// frontend/src/workbench/WorkbenchRouteContainer.test.tsx
//
// V1.5.2 P3 — container + view switcher integration.
//
// The container's data-loading path is already covered by
// `WorkbenchRouteContainer.perRun.test.tsx`. This
// file adds the V1.5.2-specific behaviour:
//   - topbar renders the three view tabs
//   - switching view via topbar updates URL `?view=`
//   - selecting `table` / `pipeline` swaps WorkbenchMain content

import {
  clickButton, clickByTestId, expectButton, expectContent, expectNoTestId, expectTestId,
  expectText, findButton, findByTestId, getButton, getByTestId, queryByTestId,
} from "../fixtures/testControls";
import { ThemeProvider } from "../theme";
import type { ReactNode } from "react";
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render as renderRaw, screen, waitFor, within } from "@testing-library/react";
const render = (ui: ReactNode) => renderRaw(<ThemeProvider>{ui}</ThemeProvider>);

import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkbenchHome, WorkbenchRouteContainer } from "./WorkbenchRouteContainer";
import * as api from "../api";
import * as notebookApi from "../notebook/notebookApi";
import type { GraphResponse } from "../lineage/types";
import type { HeadSetResponse } from "../lineage/api/graphViewTypes";
import {
  draftFixture,
  draftSummaryFixture,
  modelDraftNodeFixture,
  runCreatedFromFixture,
  sheetDraftFixture,
} from "../apiFixtures";
import { forestEdgeFixture, forestHeadFixture, forestNodeFixture } from "../apiFixtures";

// These assertions cover the retained classic route, rails and panels.
beforeEach(() => {
  localStorage.setItem("workbench:workspace", "classic"); // stale preference must not restore the shell
  localStorage.setItem("workbench:layout:/proj", "lineage");
  localStorage.setItem("workbench:agent-mode", "docked");
  sessionStorage.clear();
});

const routerFuture = { v7_startTransition: true, v7_relativeSplatPath: true };

vi.mock("../capabilities/useCapabilities", () => ({
  useCapabilities: () => ({
    data: {
      schema_version: 1,
      model_types: [{ key: "auto", label: "Auto", group: "auto" }],
      imputation_methods: [],
    },
  }),
}));

vi.mock("../llm/LlmProviderManager", () => ({
  LlmProviderManager: () => (
    <div data-testid="llm-provider-manager">
      <div data-testid="llm-provider-editor">Add provider</div>
    </div>
  ),
}));

// Observe the shared refresh context through the migrated Runs table.
const { railTokenProbe, submissionProbe } = vi.hoisted(() => ({
  railTokenProbe: { tokens: [] as number[] },
  submissionProbe: {draft: null as import("../lineage/drafts/DraftActionsContext").DraftActionsValue | null,
    rerun: null as import("../lineage/detail/RerunContext").RerunContextValue | null},
}));
vi.mock("../lineage/drafts/DraftActionsContext", async () => {
  const actual = await vi.importActual<typeof import("../lineage/drafts/DraftActionsContext")>("../lineage/drafts/DraftActionsContext");
  const React = await import("react");
  const {useRerun} = await import("../lineage/detail/RerunContext");
  return {...actual, DraftActionsProvider: (props: Parameters<typeof actual.DraftActionsProvider>[0]) => {
    submissionProbe.draft = props.value;
    submissionProbe.rerun = useRerun();
    return React.createElement(actual.DraftActionsProvider, props);
  }};
});
vi.mock("../workspace/RunsTable", async () => {
  const actual = await vi.importActual<typeof import("../workspace/RunsTable")>("../workspace/RunsTable");
  const React = await import("react");
  const { useRailRefreshToken } = await import("./RailRefreshContext");
  return { RunsTable: (props: Parameters<typeof actual.RunsTable>[0]) => {
    railTokenProbe.tokens.push(useRailRefreshToken());
    return React.createElement(actual.RunsTable, props);
  } };
});

function fakeGraph(): GraphResponse {
  return {
    schema_version: 3,
    run_id: "r1",
    legacy: false,
    stats: { node_count: 1, edge_count: 0, leaf_count: 1, has_dp_count: 0 },
    nodes: {
      n1: {
        id: "n1",
        kind: "dataset_stage",
        display_label: "Raw",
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
        // schema v3 stage
        stage: "source",
      } as never,
    },
    edges: {},
    branches: {},
  };
}

function mountAt(initialPath: string) {
  vi.spyOn(api, "getRunGraph").mockResolvedValue(fakeGraph());
  // The graph view always tries the cross-run forest first; a legacy head-set makes it
  // fall back to the per-run graph (these tests exercise the shell, not the forest).
  vi.spyOn(api, "fetchProjectForest").mockResolvedValue({ legacy: true } as never);
  return renderRunRoute(initialPath, "r1");
}

function dispatchPointerDrag(
  target: Element,
  type: "pointerdown" | "pointermove" | "pointerup",
  clientY: number,
) {
  const event = new MouseEvent(type, { bubbles: true, clientY });
  Object.defineProperty(event, "pointerId", { value: 1 });
  fireEvent(target, event);
}

function dispatchHorizontalPointerDrag(
  target: Element,
  type: "pointerdown" | "pointermove" | "pointerup",
  clientX: number,
) {
  const event = new MouseEvent(type, { bubbles: true, clientX });
  Object.defineProperty(event, "pointerId", { value: 1 });
  fireEvent(target, event);
}

function forestResponse(focusKey = "hash_model"): HeadSetResponse {
  return {
    schema_version: 2,
    legacy: false,
    nodes: {
      hash_source: forestNodeFixture({
        id: "source:upload",
        kind: "dataset_stage",
        display_label: "Source",
        stage: "source",
        summary: null,
        trust: "ok",
        trust_reason: null,
        parent_stage_id: null,
        decision_points: [],
        node_hash: "hash_source",
        producing_stage: "source",
        cas_ref: null,
        runs: ["run_a", "run_child"],
      }),
      [focusKey]: forestNodeFixture({
        id: "model:ols_1",
        kind: "model",
        display_label: focusKey === "hash_child" ? "Child OLS" : "Original OLS",
        stage: "model",
        summary: null,
        trust: "ok",
        trust_reason: null,
        parent_stage_id: null,
        decision_points: [],
        node_hash: focusKey,
        producing_stage: "model",
        cas_ref: null,
        runs: focusKey === "hash_child" ? ["run_child"] : ["run_a"],
        editable: true,
        op_type: "ols",
        schema_id: "ols@v1",
        editable_schema_source: "run_inputs",
        editable_schema: [
          {
            kind: "select",
            key: "covariance",
            label: "Covariance",
            options: ["clustered", "robust"],
            value: "clustered",
          },
        ],
      }),
    },
    edges: [forestEdgeFixture({ source: "hash_source", target: focusKey })],
    heads: [
      forestHeadFixture({
        run_id: "run_a",
        head_node_hash: "hash_model",
        from_node: null,
        rerun_of: null,
        rerun_reason: null,
        status: "completed",
        created_at: "2026-06-27T00:00:00Z",
      }),
      forestHeadFixture({
        run_id: "run_child",
        head_node_hash: "hash_child",
        from_node: "model:ols_1",
        rerun_of: "run_a",
        rerun_reason: "manual_override",
        status: "completed",
        created_at: "2026-06-27T00:01:00Z",
      }),
    ],
  };
}

function forkedForestResponse(): HeadSetResponse {
  const response: HeadSetResponse = {
    ...forestResponse("hash_model"),
    nodes: {
      ...forestResponse("hash_model").nodes,
      hash_model: {
        ...forestResponse("hash_model").nodes.hash_model,
        runs: ["run_a", "run_null_created"],
      },
      hash_child: forestNodeFixture({
        id: "model:ols_1",
        kind: "model",
        display_label: "Child OLS",
        stage: "model",
        summary: null,
        trust: "ok",
        trust_reason: null,
        parent_stage_id: null,
        decision_points: [],
        node_hash: "hash_child",
        producing_stage: "model",
        cas_ref: null,
        runs: ["run_child"],
        editable: true,
        op_type: "ols",
        schema_id: "ols@v1",
        editable_schema_source: "run_inputs",
        editable_schema: [
          {
            kind: "select",
            key: "covariance",
            label: "Covariance",
            options: ["clustered", "robust"],
            value: "robust",
          },
        ],
      }),
    },
    edges: [
      forestEdgeFixture({ source: "hash_source", target: "hash_model" }),
      forestEdgeFixture({ source: "hash_source", target: "hash_child" }),
    ],
    heads: [
      forestHeadFixture({
        run_id: "run_child",
        head_node_hash: "hash_child",
        from_node: "model:ols_1",
        rerun_of: "run_a",
        rerun_reason: "manual_override",
        status: "completed",
        created_at: "2026-06-27T00:01:00Z",
      }),
      forestHeadFixture({
        run_id: "run_null_created",
        head_node_hash: "hash_model",
        from_node: null,
        rerun_of: null,
        rerun_reason: null,
        status: "completed",
        created_at: null,
      }),
      forestHeadFixture({
        run_id: "run_a",
        head_node_hash: "hash_model",
        from_node: null,
        rerun_of: null,
        rerun_reason: null,
        status: "completed",
        created_at: "2026-06-27T00:00:00Z",
      }),
    ],
  };
  return response;
}

function forkedForestResponseWithProducedOp(): HeadSetResponse {
  const response = forkedForestResponse();
  return {
    ...response,
    nodes: {
      ...response.nodes,
      hash_child: {
        ...response.nodes.hash_child,
        id: "model:ols_child",
      },
    },
  };
}

const sourcePath = "/?tab=lineage&tabs=hash_model&active=hash_model";

function renderRunRoute(initialPath: string, runId = "run_a", home = false) {
  return render(<MemoryRouter initialEntries={[initialPath]} future={routerFuture}>
    <Routes>
      <Route path="*" element={home
        ? <WorkbenchHome projectRoot="/proj"/>
        : <WorkbenchRouteContainer projectRoot="/proj" runId={runId}/>}/>
    </Routes>
  </MemoryRouter>);
}

function rerunReply(): api.RerunResponseV1 {
  return {
    run_id: "run_child",
    new_run_id: "run_child",
    new_active_head_id: "run_child",
    focus: null,
    rerun_from: {
      owner_run_id: "run_a",
      op_node_id: "model:ols_1",
      node_hash: "hash_model",
      forest_node_key: "hash_model",
    },
    produced_lineage: null,
    accepted_context: null,
  };
}

function mountForestAt(initialPath: string,
  snapshots = [forestResponse("hash_model"), forestResponse("hash_child")], reply = rerunReply(),
) {
  vi.spyOn(api, "fetchRunDetail").mockResolvedValue({status: "completed"} as never);
  const forest = vi.spyOn(api, "fetchProjectForest");
  for (const snapshot of snapshots) forest.mockResolvedValueOnce(snapshot);
  vi.spyOn(api, "rerunFromNode").mockResolvedValue(reply);
  return renderRunRoute(initialPath);
}

function confirmOperationRerun() {
  clickByTestId("operation-rerun-submit");
  expectTestId("manual-patch-preview");
  clickByTestId("operation-rerun-submit");
}

describe("WorkbenchRouteContainer", () => {
  it("opens Report by itself and keeps all tabs accessible when review is expanded", async () => {
    mountForestAt("/?view=graph&tabs=hash_model&active=hash_model");
    await findByTestId("detail-drawer");

    clickByTestId("workspace-view-report");
    expectNoTestId("detail-drawer");
    expectNoTestId("report-review-panel");
    clickButton("Expand report review");
    expect(await findByTestId("report-review-panel")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Report review" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /^Original OLS · Run / })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Timeline" })).toBeInTheDocument();
  });

  it("folds inherited details on document views while preserving the Agent and the Analysis tab", async () => {
    mountForestAt("/?view=graph&tabs=hash_model&active=hash_model&focus=hash_model");
    await findByTestId("detail-drawer");
    const composer = await screen.findByRole("textbox", { name: "Ask Agent" });
    fireEvent.change(composer, { target: { value: "Keep this draft" } });
    for (const page of ["data", "table", "plans"]) {
      clickByTestId("workspace-view-" + page);
      expect(getByTestId("workbench-main")).toHaveAttribute("data-view", page);
      expectNoTestId("detail-drawer");
      expect(screen.getByRole("textbox", { name: "Ask Agent" })).toHaveValue("Keep this draft");
      clickButton("Expand node panel");
      expect(await findByTestId("detail-drawer")).toBeVisible();
      clickButton("Collapse node panel");
      expectNoTestId("detail-drawer");
    }
    clickByTestId("workspace-view-graph");
    expect(await findByTestId("detail-drawer")).toBeVisible();
    expect(screen.getByRole("tab", { name: /^Original OLS · Run / })).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("textbox", { name: "Ask Agent" })).toHaveValue("Keep this draft");
  });

  it("makes Open Report focus the top report composer even when already on Report", async () => {
    vi.spyOn(api, "fetchRunArtifacts").mockResolvedValue({ groups: [] });
    mountForestAt("/?view=report&tabs=report:review&active=report:review");
    await findByTestId("report-review-empty");

    clickButton("Open Report");

    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Report instruction" })).toHaveFocus(),
    );
  });

  it("keeps floating Report review above the Workbench when the view changes", async () => {
    mountForestAt("/?view=graph&tabs=hash_model&active=hash_model");
    await findByTestId("detail-drawer");
    await findByTestId("detail-drawer");
    clickByTestId("workspace-view-report");
    clickButton("Expand report review");
    await findByTestId("report-review-panel");

    clickButton("Float report review");
    expect(getByTestId("report-review-floating")).toHaveAttribute("data-pinned", "false");
    clickButton("Pin report review");
    expect(getByTestId("report-review-floating")).toHaveAttribute("data-pinned", "true");
    expect(getButton("Drag report review")).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    clickButton("Collapse report review");
    expect(getByTestId("report-review-panel")).toHaveAttribute("data-collapsed", "true");
    expect(getByTestId("report-review-floating")).toHaveClass("report-review-floating--collapsed");
    expectButton("Expand report review");
    clickButton("Expand report review");
    clickByTestId("workspace-view-table");
    await waitFor(() => expect(queryByTestId("table-view-loading")).not.toBeInTheDocument());

    expectTestId("report-review-floating");
    expect(
      queryByTestId("report-review-empty")
      || queryByTestId("report-review-load-error"),
    ).toBeInTheDocument();
    await act(async () => { clickButton("Dock report review"); });
    expect(queryByTestId("report-review-floating")).not.toBeInTheDocument();
  });

  it("gives node panels the same float, pin, and collapse controls as Report review", async () => {
    sessionStorage.removeItem("workbench:node-panel:/proj");
    mountForestAt("/?view=table&tabs=hash_model&active=hash_model");
    await findByTestId("detail-drawer");
    await findByTestId("detail-drawer");

    expectButton("Float node panel");
    expectButton("Pin node panel");
    expect(getButton("Collapse node panel")).toBeEnabled();
    expectButton(/node actions/i);
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    expectButton(/^Close Original OLS · Run .* tab$/);

    clickButton("Float node panel");
    expect(getByTestId("node-panel-floating")).toHaveAttribute("data-pinned", "false");
    expectButton("Pin node panel");
    expectButton(/node actions/i);
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    expectButton(/^Close Original OLS · Run .* tab$/);

    clickButton("Pin node panel");
    expect(getByTestId("node-panel-floating")).toHaveAttribute("data-pinned", "true");
    clickButton("Collapse node panel");
    expect(getByTestId("node-panel-floating")).toHaveAttribute("data-collapsed", "true");
    expect(queryByTestId("basic-info-section")).not.toBeInTheDocument();
    expectButton("Expand node panel");
    expectButton(/node actions/i);
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();

    clickButton("Expand node panel");
    clickByTestId("workspace-view-graph");
    expectTestId("node-panel-floating");
    expectTestId("basic-info-section");

    clickButton("Dock node panel");
    expect(queryByTestId("node-panel-floating")).not.toBeInTheDocument();
    sessionStorage.removeItem("workbench:node-panel:/proj");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  });

  it("provides four corner resize handles for a floating node panel", async () => {
    sessionStorage.removeItem("workbench:node-panel:/proj");
    mountForestAt("/?view=table&tabs=hash_model&active=hash_model");
    await findByTestId("detail-drawer");

    clickButton("Float node panel");
    const floating = await findByTestId("node-panel-floating");
    expect(getButton("Node actions")).toHaveClass(
      "node-action-menu__trigger",
    );
    expect(getButton("Drag node panel")).toHaveClass(
      "panel-window-drag-handle",
    );

    const corners = ["top-left", "top-right", "bottom-left", "bottom-right"];
    for (const corner of corners) {
      expect(
        within(floating).getByRole("button", {
          name: `Resize node panel from ${corner}`,
        }),
      ).toBeInTheDocument();
    }

    const topLeft = within(floating).getByRole("button", {
      name: "Resize node panel from top-left",
    });
    fireEvent.pointerDown(topLeft, { clientX: 100, clientY: 100, pointerId: 1 });
    expect(floating).toHaveAttribute("data-resizing", "true");
    fireEvent.pointerUp(topLeft, { clientX: 100, clientY: 100, pointerId: 1 });
    expect(floating).toHaveAttribute("data-resizing", "false");
    sessionStorage.removeItem("workbench:node-panel:/proj");
  });

  it("detaches a floating node tab while keeping other docked tabs visible", async () => {
    sessionStorage.removeItem("workbench:node-panel:/proj");
    mountForestAt("/?view=table&tabs=hash_model,report:review&active=hash_model");
    await findByTestId("detail-drawer");

    const dockedTabs = getByTestId("panel-host-tabs");
    expect(within(dockedTabs).getByRole("tab", { name: /^Original OLS · Run / })).toBeInTheDocument();
    expect(within(dockedTabs).getByRole("tab", { name: "Report review" })).toBeInTheDocument();

    clickButton("Float node panel");

    await waitFor(() => {
      expectTestId("node-panel-floating");
      // The review's tab waits here; its panel opens beside the report, not over this document.
      expect(getByTestId("panel-host")).toHaveAttribute("data-active-kind", "none");
    });
    expect(within(getByTestId("node-panel-floating")).getByRole("tab", { name: /^Original OLS · Run / })).toBeInTheDocument();
    expect(within(getByTestId("node-panel-floating")).queryByRole("tab", { name: "Report review" })).toBeNull();

    clickButton("Dock node panel");

    await waitFor(() => {
      expect(queryByTestId("node-panel-floating")).not.toBeInTheDocument();
      expect(getByTestId("panel-host")).toHaveAttribute("data-active-kind", "node");
    });
    expect(within(getByTestId("panel-host-tabs")).getByRole("tab", { name: /^Original OLS · Run / })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(within(getByTestId("panel-host-tabs")).getByRole("tab", { name: "Report review" })).toBeInTheDocument();
    sessionStorage.removeItem("workbench:node-panel:/proj");
  });

  it("keeps project settings out of the inner workbench action bar", async () => {
    mountAt("/?tab=lineage");
    await findByTestId("graph-workbench");

    expectNoTestId("workbench-topbar-settings");
    expectNoTestId("topbar-action-generateReport");
    expectNoTestId("topbar-action-rerun");
  });

  it("renders the topbar with two view tabs once data loads (Pipeline retired v1.6.7)", async () => {
    mountAt("/?tab=lineage");
    expect(await findByTestId("workspace-topbar")).toBeInTheDocument();
    expectTestId("workspace-view-graph");
    expectTestId("workspace-view-table");
    // v1.6.7: the Pipeline tab entry is retired (view merges into the graph).
    expectNoTestId("workspace-view-pipeline");
  });

  it("defaults to graph view (mounts GraphView)", async () => {
    mountAt("/?tab=lineage");
    expect(await findByTestId("graph-workbench")).toBeInTheDocument();
    expectNoTestId("view-table");
    expectNoTestId("view-pipeline");
  });

  it("switches to TableView when ?view=table", async () => {
    mountAt("/?tab=lineage&view=table");
    expect(await findByTestId("view-table")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "true");
  });

  it("Pipeline view stays reachable via ?view=pipeline deep link (tab retired v1.6.7)", async () => {
    // The clickable tab is gone, but the "pipeline" ViewMode + PipelineView are
    // kept as a URL deep-link fallback (see WorkbenchTopbar VIEW_TABS comment).
    mountAt("/?tab=lineage&view=pipeline");
    expect(await findByTestId("view-pipeline")).toBeInTheDocument();
    expect(getByTestId("view-pipeline")).toBeVisible();
  });

  it("active tab carries aria-selected=true", async () => {
    mountAt("/?tab=lineage&view=table");
    const tableTab = await findByTestId("workspace-view-table");
    expect(tableTab).toHaveAttribute("aria-selected", "true");
    expect(getByTestId("workspace-view-graph")).toHaveAttribute(
      "aria-selected",
      "false",
    );
  });

  // V1.5.2 P8 — these scenarios moved from GraphWorkbench.test.tsx
  // because DetailDrawer / RawJsonModal / ⌘J / Escape were hoisted
  // out of GraphView up to WorkbenchShell (plan §2 final layout).
  // Behaviour preserved; tests now mount the full container.
  describe("selection / drawer / modal — P8 hoisted from GraphView", () => {
    it("renders DetailDrawer when ?tabs=...&active=... resolves to a real node", async () => {
      mountAt("/?tab=lineage&tabs=n1&active=n1");
      expect(await findByTestId("detail-drawer")).toBeInTheDocument();
      expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
        "Raw",
      );
    });

    it("suppresses DetailDrawer when ?tabs= points at a node not in this run (cross-run leak guard)", async () => {
      mountAt("/?tab=lineage&tabs=ghost&active=ghost");
      // Wait for the canvas to mount so we know the load resolved.
      await findByTestId("graph-workbench");
      expectNoTestId("detail-drawer");
    });

    it("⌘J keydown opens RawJsonModal when a node is selected", async () => {
      mountAt("/?tab=lineage&tabs=n1&active=n1");
      await findByTestId("detail-drawer");
      fireEvent.keyDown(window, { key: "j", metaKey: true });
      expectTestId("raw-json-modal");
    });

    it("⌘J with no selected node is a no-op (modal does not appear)", async () => {
      mountAt("/?tab=lineage");
      await findByTestId("graph-workbench");
      fireEvent.keyDown(window, { key: "j", metaKey: true });
      expectNoTestId("raw-json-modal");
    });

    it("opens the right drawer from a node click while Agent is active", async () => {
      mountAt("/?tab=lineage&panel=agent");
      await findByTestId("graph-workbench");

      const [firstNode] = await screen.findAllByTestId("graph-node");
      fireEvent.click(firstNode);

      const drawer = await findByTestId("detail-drawer");
      expect(drawer).toBeInTheDocument();
      expect(getByTestId("workspace-stage")).toContainElement(drawer);
    });

    it("S1: Escape with modal open closes only the modal, NOT the selection", async () => {
      mountAt("/?tab=lineage&tabs=n1&active=n1");
      await findByTestId("detail-drawer");
      fireEvent.keyDown(window, { key: "j", metaKey: true });
      expectTestId("raw-json-modal");
      fireEvent.keyDown(window, { key: "Escape" });
      expectNoTestId("raw-json-modal");
      // Drawer still mounted = selection survived Escape.
      expectTestId("detail-drawer");
    });

    it("Escape with no modal clears the selection (drawer dismounts)", async () => {
      mountAt("/?tab=lineage&tabs=n1&active=n1");
      await findByTestId("detail-drawer");
      fireEvent.keyDown(window, { key: "Escape" });
      expectNoTestId("detail-drawer");
    });
  });

  describe("migrated workspace layout", () => {
    it("ignores Classic preferences and keeps one workspace with an independent Agent", async () => {
      mountAt("/?workspace=classic&tab=lineage");
      await findByTestId("workspace-shell");
      expectNoTestId("run-rail");
      expectButton("Add step");
      expect(screen.getAllByRole("textbox", { name: "Ask Agent" })).toHaveLength(1);
    });
    it("keeps Runs, Logs and Activity reachable when switching to Tables", async () => {
      mountAt("/?tab=lineage&view=table");
      await findByTestId("view-table");
      for (const name of ["Timeline", "Runs", "Logs", "Activity"]) expect(screen.getByRole("tab", { name })).toBeInTheDocument();
      fireEvent.click(screen.getByRole("tab", { name: "Logs" }));
      expect(screen.getByRole("tabpanel")).toBeInTheDocument();
    });
    it("folds the bottom panel while keeping its selected tab", async () => {
      mountAt("/?tab=lineage&panelOpen=0");
      await findByTestId("workspace-shell");
      fireEvent.click(screen.getByRole("tab", { name: "Activity" }));
      clickButton("Fold the bottom panel");
      expect(screen.queryByRole("tabpanel")).toBeNull();
      clickButton("Open the bottom panel");
      expect(screen.getByRole("tab", { name: "Activity" })).toHaveAttribute("aria-selected", "true");
    });
    it("keeps a single composer available independently of the bottom panel", async () => {
      mountAt("/?tab=lineage&panel=agent");
      await findByTestId("workspace-shell");
      expect(screen.getAllByRole("textbox", { name: "Ask Agent" })).toHaveLength(1);
      fireEvent.click(screen.getByRole("tab", { name: "Logs" }));
      clickButton("Fold the bottom panel");
      expect(screen.getByRole("textbox", { name: "Ask Agent" })).toBeEnabled();
    });
    it("resizes the document inspector on Tables", async () => {
      mountAt("/?tab=lineage&view=table&tabs=n1&active=n1");
      await findByTestId("detail-drawer");
      const splitter = getByTestId("panel-host-resizer");
      dispatchHorizontalPointerDrag(splitter, "pointerdown", 1000);
      dispatchHorizontalPointerDrag(splitter, "pointermove", 900);
      dispatchHorizontalPointerDrag(splitter, "pointerup", 900);
      expect(sessionStorage.getItem("workbench:detailDrawerWidth:/proj")).toBe("560");
    });
    it("persists bottom panel height without moving the Agent", async () => {
      mountAt("/?tab=lineage");
      await findByTestId("workspace-shell");
      fireEvent.click(screen.getByRole("tab", { name: "Logs" }));
      const splitter = screen.getByRole("separator", { name: "Bottom panel height" });
      fireEvent.keyDown(splitter, { key: "ArrowUp" });
      expect(sessionStorage.getItem("workbench:bottom:height:/proj")).toBe("264");
      expect(screen.getByRole("textbox", { name: "Ask Agent" })).toBeEnabled();
    });
    it("passes project identity to Runs on slug routes", async () => {
      vi.spyOn(api, "fetchRuns").mockResolvedValue({ runs: [{ run_id: "saved", status: "completed" } as never] });
      mountAt("/p/slug/graph?view=table");
      await findByTestId("view-table");
      fireEvent.click(screen.getByRole("tab", { name: "Runs" }));
      expect(await findByTestId("ws-run-saved")).toBeInTheDocument();
      expect(api.fetchRuns).toHaveBeenCalledWith("/proj");
    });
  });

  it("switches active head and selects focus after context-driven rerun success", async () => {
    mountForestAt(sourcePath);
    expect(await findByTestId("detail-drawer")).toBeInTheDocument();
    expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
      "Original OLS",
    );

    fireEvent.click(screen.getByRole("tab", { name: "Specification" }));

    fireEvent.change(screen.getByRole("combobox", { name: "Covariance" }), { target: { value: "robust" } });
    confirmOperationRerun();

    await waitFor(() =>
      expect(getByTestId("forest-head-run_child")).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
      {timeout: 3000},
    );
    expect(getByTestId("forest-heads")).toHaveClass(
      "wb-run-version-picker",
    );
    expect(getByTestId("forest-head-run_child")).toHaveClass(
      "wb-run-version-picker__button",
    );
    await waitFor(() =>
      expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
        "Child OLS",
      ),
    );
  });

  it("selects the child run node by op node when the response focus key still names the parent", async () => {
    mountForestAt(sourcePath, [forestResponse("hash_model"), forkedForestResponse()]);
    expect(await findByTestId("detail-drawer")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Specification" }));

    fireEvent.change(screen.getByRole("combobox", { name: "Covariance" }), { target: { value: "robust" } });
    confirmOperationRerun();

    await waitFor(() =>
      expect(getByTestId("forest-head-run_child")).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
      {timeout: 3000},
    );
    await waitFor(() =>
      expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
        "Child OLS",
      ),
    );
  });

  it("keeps polling and selects the child run node when context rerun returns focus null before the child is indexed", async () => {
    mountForestAt(sourcePath, [forestResponse("hash_model"), forestResponse("hash_model"), forkedForestResponse()]);
    expect(await findByTestId("detail-drawer")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Specification" }));

    fireEvent.change(screen.getByRole("combobox", { name: "Covariance" }), { target: { value: "robust" } });
    confirmOperationRerun();

    await waitFor(() => expect(api.fetchProjectForest).toHaveBeenCalledTimes(3), {timeout: 3000});
    await waitFor(() =>
      expect(getByTestId("forest-head-run_child")).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
      {timeout: 3000},
    );
    await waitFor(() =>
      expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
        "Child OLS",
      ),
    );
  });

  it("uses produced lineage pending_index to poll by rerun request id without guessing runs[0]", async () => {
    mountForestAt(sourcePath, [
      forestResponse("hash_model"), forestResponse("hash_model"), forkedForestResponseWithProducedOp(),
    ], {
      ...rerunReply(),
      rerun_from: {
        owner_run_id: "run_source",
        op_node_id: "model:source_ols",
        node_hash: "hash_source",
        forest_node_key: "hash_source::model:source_ols",
      },
      produced_lineage: {
        produced_owner_run_id: "run_child",
        produced_op_node_id: "model:ols_child",
        produced_node_hash: "hash_child",
        rerun_request_id: "req_focus",
        status: "pending_index",
        rerun_from: {
          owner_run_id: "run_source",
          op_node_id: "model:source_ols",
          node_hash: "hash_source",
          context_fingerprint: "nocv1:source",
          rerun_request_id: "req_focus",
        },
      },
    });
    expect(await findByTestId("detail-drawer")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Specification" }));

    fireEvent.change(screen.getByRole("combobox", { name: "Covariance" }), { target: { value: "robust" } });
    confirmOperationRerun();

    await waitFor(() => expect(api.fetchProjectForest).toHaveBeenCalledTimes(3), {timeout: 3000});
    await waitFor(() =>
      expect(getByTestId("forest-head-run_child")).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
      {timeout: 3000},
    );
    await waitFor(() =>
      expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
        "Child OLS",
      ),
    );
  });

  it("uses draft pending query params to poll and select the child run node", async () => {
    vi.spyOn(api, "fetchProjectForest")
      .mockResolvedValueOnce(forestResponse("hash_model"))
      .mockResolvedValueOnce(forkedForestResponse());
    renderRunRoute(
      "/?tab=lineage&pending_source_run_id=run_a&pending_source_model_node_id=model:ols_1&pending_source_op_node_id=model:ols_1",
      "run_child",
    );

    await waitFor(() => expect(api.fetchProjectForest).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(getByTestId("forest-head-run_child")).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
    );
    await waitFor(() =>
      expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
        "Child OLS",
      ),
    );
  });

  it("fetches persisted drafts on mount to hydrate the forest", async () => {
    vi.spyOn(api, "fetchProjectForest").mockResolvedValue(
      forestResponse("hash_model"),
    );
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
    renderRunRoute("/?tab=lineage");
    await waitFor(() =>
      expect(api.listPipelineDrafts).toHaveBeenCalledWith(expect.any(String)),
    );
  });

  // ── v1.6.8 T11 — project-keyed WorkbenchHome ──
  describe("WorkbenchHome (project-keyed, T11)", () => {
    function emptyForestBody(): HeadSetResponse {
      return {
        schema_version: 2,
        legacy: false,
        nodes: {},
        edges: [],
        heads: [],
      };
    }

    function allLegacyProjectBody(): HeadSetResponse {
      return {
        ...emptyForestBody(),
        families: [
          { family_root: "legacy_run", members: ["legacy_run", "legacy_child"] },
        ],
      };
    }

    function legacyGraph(runId = "legacy_run"): GraphResponse {
      return {
        ...fakeGraph(),
        run_id: runId,
        legacy: true,
        nodes: {},
        edges: {},
        stats: { node_count: 0, edge_count: 0, leaf_count: 0, has_dp_count: 0 },
      };
    }

    function genesisDraftResponse(): api.PipelineDraftResponse {
      return {
        draft_hash: "h_genesis",
        draft: sheetDraftFixture(),
      };
    }

    function mountHome(focusRunId?: string, initialEntry = "/") {
      return render(
        <MemoryRouter initialEntries={[initialEntry]} future={routerFuture}>
          <Routes>
            <Route
              path="*"
              element={
                <WorkbenchHome projectRoot="/proj" focusRunId={focusRunId} />
              }
            />
          </Routes>
        </MemoryRouter>,
      );
    }

    it("zero-run project renders the empty canvas with the genesis CTA", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      mountHome();

      expect(await findByTestId("genesis-cta")).toBeInTheDocument();
      expectText("Start with your data");
      expectContent("genesis-cta", "Import data");
      // The empty canvas replaces the shell entirely.
      expectNoTestId("workbench-route");
    });

    it("waits for persisted genesis-draft hydration before exposing the empty canvas", async () => {
      let resolveSummaries!: (summaries: api.PipelineDraftSummary[]) => void;
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      vi.spyOn(api, "listPipelineDrafts").mockReturnValue(
        new Promise<api.PipelineDraftSummary[]>((resolve) => {
          resolveSummaries = resolve;
        }),
      );
      vi.spyOn(api, "getPipelineDraft").mockResolvedValue(genesisDraftResponse());
      mountHome();

      await waitFor(() => expect(api.listPipelineDrafts).toHaveBeenCalledWith("/proj"));
      expectNoTestId("workspace-project-start");

      await act(async () => {
        resolveSummaries([
          draftSummaryFixture({ draft_id: "genesis_d1", draft_hash: "h_genesis", model_type: null }),
        ]);
        await Promise.resolve();
      });
      expect(await findByTestId("graph-workbench")).toBeInTheDocument();
    });

    it("clicking the genesis CTA opens the New analysis dialog", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
      mountHome();

      fireEvent.click(await findByTestId("genesis-cta"));
      expectTestId("new-analysis-dialog");
      expectTestId("genesis-wizard");
    });

    it("New analysis opens as a titled modal card and Escape closes it", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(forestResponse());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
      mountHome();

      fireEvent.click(await findButton("New analysis"));
      const dialog = screen.getByRole("dialog", { name: "New analysis" });
      expect(dialog).toHaveAttribute("aria-modal", "true");
      expect(dialog).toContainElement(getByTestId("genesis-wizard"));
      expect(screen.getByLabelText("Dataset file")).toHaveFocus();

      fireEvent.keyDown(screen.getByLabelText("Dataset file"), { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "New analysis" })).toBeNull());
    });

    it("opens the genesis wizard automatically for newly created project handoff URLs", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
      mountHome(undefined, "/p/slug/graph?genesis=1");

      expect(await findByTestId("new-analysis-dialog")).toBeInTheDocument();
      expectTestId("genesis-wizard");
    });

    it("opens the genesis wizard from the handoff URL when the project already has runs", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(forestResponse());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
      mountHome(undefined, "/p/slug/graph?genesis=1");

      expect(await findByTestId("new-analysis-dialog")).toBeInTheDocument();
      expectTestId("genesis-wizard");
    });

    it("existing projects expose a visible New analysis action after the dialog closes", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(forestResponse());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
      mountHome(undefined, "/p/slug/graph?open_genesis=1");

      expect(await findByTestId("new-analysis-dialog")).toBeInTheDocument();
      clickButton("Close");
      await waitFor(() =>
        expectNoTestId("new-analysis-dialog"),
      );

      const reopen = getButton("New analysis");
      fireEvent.click(reopen);

      expectTestId("new-analysis-dialog");
    });

    it("consumes ?genesis=1 when the wizard closes so it does not reopen", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([]);
      let currentSearch: string | null = null;
      function LocationProbe() {
        currentSearch = useLocation().search;
        return null;
      }
      render(
        <MemoryRouter
          initialEntries={["/p/slug/graph?genesis=1"]}
          future={routerFuture}
        >
          <Routes>
            <Route
              path="*"
              element={
                <>
                  <LocationProbe />
                  <WorkbenchHome projectRoot="/proj" />
                </>
              }
            />
          </Routes>
        </MemoryRouter>,
      );

      expect(await findByTestId("new-analysis-dialog")).toBeInTheDocument();
      // Keep the handoff param while the dialog is open so route-state writes
      // cannot race the open transition. Closing the dialog consumes it.
      expect(currentSearch).toContain("genesis");

      clickButton("Close");
      await waitFor(() =>
        expectNoTestId("new-analysis-dialog"),
      );
      await waitFor(() => expect(currentSearch).not.toContain("genesis"));
    });

    it("legacy deep links fall back to the legacy per-run workbench when the project forest omits the run", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(allLegacyProjectBody());
      vi.spyOn(api, "getRunGraphHeadSet").mockResolvedValue({
        legacy: true,
        schema_version: 3,
        nodes: {},
        edges: {},
      } as never);
      vi.spyOn(api, "getRunGraph").mockResolvedValue(legacyGraph());
      mountHome("legacy_run");

      expect(await findByTestId("legacy-banner")).toBeInTheDocument();
      expect(api.getRunGraphHeadSet).toHaveBeenCalledWith("/proj", "legacy_run");
      expect(api.getRunGraph).toHaveBeenCalledWith("/proj", "legacy_run");
      expectNoTestId("workspace-project-start");
    });

    it("renders a guardrail-blocked run as blocked rather than legacy", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(allLegacyProjectBody());
      vi.spyOn(api, "fetchRunDetail").mockResolvedValue({
        run_id: "run_blocked",
        status: "blocked",
        errors: { issues: [{ code: "MIN_MODEL_N" }] },
      } as never);

      mountHome("run_blocked");

      expect(await findByTestId("blocked-run-notice")).toHaveTextContent(
        "This analysis was blocked before lineage was recorded.",
      );
      expectNoTestId("legacy-banner");
      expect(api.getRunGraph).not.toHaveBeenCalledWith("/proj", "run_blocked");
    });

    it("states why a run was blocked when the reason is recorded", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(allLegacyProjectBody());
      vi.spyOn(api, "fetchRunDetail").mockResolvedValue({
        run_id: "run_blocked_why", status: "blocked",
        errors: { issues: [{ severity: "BLOCKER", code: "MIN_MODEL_N", message: "Only 4 rows are complete." }] },
      } as never);
      mountHome("run_blocked_why");
      expect(await findByTestId("blocked-run-notice")).toHaveTextContent("Only 4 rows are complete.");
    });

    it("shows the original reason for saved blocks with lowercase severity before a graph exists", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(allLegacyProjectBody());
      vi.spyOn(api, "fetchRunDetail").mockResolvedValue({
        run_id: "early_stop", status: "blocked",
        errors: {issues: [
          {severity: "warning", code: "W", message: "Warning first."},
          {severity: "blocker", code: "B", message: "Keep the sampling design and omit imputation."},
        ]},
      } as never);
      mountHome("early_stop");
      const notice = await findByTestId("blocked-run-notice");
      expect(notice).toHaveTextContent("Keep the sampling design and omit imputation.");
      expect(notice).not.toHaveTextContent("Warning first.");
      expect(within(notice).getByRole("status")).toBeVisible();
    });

    function runWithoutMap(runId: string, status: string, message?: string) {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(allLegacyProjectBody());
      vi.spyOn(api, "getRunGraphHeadSet").mockResolvedValue({ legacy: true, schema_version: 3, nodes: {}, edges: {} } as never);
      vi.spyOn(api, "getRunGraph").mockResolvedValue(legacyGraph(runId));
      return vi.spyOn(api, "fetchRunDetail").mockResolvedValue({
        run_id: runId, status, errors: { issues: message ? [{ severity: "BLOCKER", code: "X", message }] : [] },
      } as never);
    }

    it.each([
      ["failed", "Analysis failed", "The outcome is separated by region[west]. Remove it."],
      ["cancelled", "Analysis stopped", undefined],
      ["interrupted", "Analysis interrupted", "The app closed."],
      ["partial", "Analysis finished in part", undefined],
      ["PERSISTENCE_INCOMPLETE", "Results not fully saved", undefined],
    ])("a %s run without a map says what happened instead of claiming an old version", async (status, title, message) => {
      runWithoutMap(`run_${status}`, status, message);
      mountHome(`run_${status}`);
      const notice = await findByTestId("run-outcome-notice");
      expect(notice).toHaveTextContent(title);
      if (message) expect(notice).toHaveTextContent(message);
      if (message) expect(document.body).toHaveTextContent(`${title}: `);
      expectNoTestId("legacy-banner");
      expect(document.body).not.toHaveTextContent("V1.4");
    });

    it("keeps the reason of a failed run above its tables", async () => {
      runWithoutMap("run_failed_tables", "failed", "Not full rank.");
      mountHome("run_failed_tables", "/?view=table");
      expect(await findByTestId("run-outcome-notice")).toHaveTextContent("Not full rank.");
    });

    it("a completed run without a map is the only one described as older than the map", async () => {
      runWithoutMap("run_old", "completed");
      mountHome("run_old");
      expect(await findByTestId("legacy-banner")).toHaveTextContent("Lineage tracking became available with V1.4.0.");
      expectNoTestId("run-outcome-notice");
    });

    it("a running analysis gives way to its map once it completes", async () => {
      const detail = runWithoutMap("run_a", "running");
      let end: (value: never) => void = () => undefined;
      vi.spyOn(api, "waitForRunTerminal").mockReturnValue(new Promise((resolve) => { end = resolve; }));
      mountHome("run_a");
      expect(await findByTestId("run-outcome-notice")).toHaveTextContent("Analysis running");
      detail.mockResolvedValue({ run_id: "run_a", status: "completed", errors: { issues: [] } } as never);
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(forestResponse());
      await act(async () => end({} as never));
      await waitFor(() => expectNoTestId("run-outcome-notice"));
      expectNoTestId("legacy-banner");
    });

    it("a running analysis says so, and shows its outcome once it ends", async () => {
      const detail = runWithoutMap("run_live", "running");
      let end: (value: never) => void = () => undefined;
      const wait = vi.spyOn(api, "waitForRunTerminal").mockReturnValue(new Promise((resolve) => { end = resolve; }));
      mountHome("run_live");
      expect(await findByTestId("run-outcome-notice")).toHaveTextContent("Analysis running");
      expect(wait).toHaveBeenCalledTimes(1);
      detail.mockResolvedValue({
        run_id: "run_live", status: "failed", errors: { issues: [{ severity: "BLOCKER", code: "X", message: "No finite estimate." }] },
      } as never);
      await act(async () => end({} as never));
      await waitFor(() => expect(getByTestId("run-outcome-notice")).toHaveTextContent("No finite estimate."));
      expect(getByTestId("run-outcome-notice")).toHaveTextContent("Analysis failed");
    });

    it("all-legacy projects show an honest legacy empty state while keeping the genesis CTA", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(allLegacyProjectBody());
      mountHome();

      expect(await findByTestId("genesis-cta")).toBeInTheDocument();
      expectText(/2 earlier runs predate lineage indexing/);
      expect(screen.queryByText("This project has no data yet.")).toBeNull();
    });

    it("zero-run projects with a genesis draft render the draft island on the canvas instead of the empty canvas", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([
        draftSummaryFixture({ draft_id: "genesis_d1", draft_hash: "h_genesis", model_type: null }),
      ]);
      vi.spyOn(api, "getPipelineDraft").mockResolvedValue(genesisDraftResponse());
      mountHome();

      expect(await findByTestId("graph-workbench")).toBeInTheDocument();
      expectNoTestId("workspace-project-start");
      expect(api.getPipelineDraft).toHaveBeenCalledWith("/proj", "genesis_d1");
    });

    it("draft-only genesis reload exposes a topbar resume entry back into the wizard", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(emptyForestBody());
      vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([
        draftSummaryFixture({ draft_id: "genesis_d1", draft_hash: "h_genesis", model_type: null }),
      ]);
      vi.spyOn(api, "getPipelineDraft").mockResolvedValue(genesisDraftResponse());
      mountHome();

      expect(await findByTestId("graph-workbench")).toBeInTheDocument();
      const resume = await findButton("New analysis");
      expect(resume).toBeEnabled();
      fireEvent.click(resume);

      expectTestId("new-analysis-dialog");
      expect(await findByTestId("genesis-resume")).toBeInTheDocument();
    });

    it("with runs and NO focusRunId, the newest head (by created_at) is active", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(
        forkedForestResponse(),
      );
      mountHome();

      // run_child (created 00:01) is newer, even though it is not the last
      // head and another head has created_at=null.
      await waitFor(() =>
        expect(getByTestId("forest-head-run_child")).toHaveAttribute(
          "aria-pressed",
          "true",
        ),
      );
    });

    it("an explicit focusRunId is honored over the newest head", async () => {
      vi.spyOn(api, "fetchProjectForest").mockResolvedValue(
        forkedForestResponse(),
      );
      mountHome("run_a");

      await waitFor(() =>
        expect(getByTestId("forest-head-run_a")).toHaveAttribute(
          "aria-pressed",
          "true",
        ),
      );
      expect(getByTestId("forest-head-run_child")).toHaveAttribute(
        "aria-pressed",
        "false",
      );
    });

    it("polls the project forest until a just-completed focused run is indexed", async () => {
      const initial = forestResponse();
      initial.heads = [initial.heads[0]];
      initial.nodes.hash_model = {
        ...initial.nodes.hash_model,
        runs: ["run_a"],
      };
      const indexed: HeadSetResponse = {
        ...initial,
        nodes: {
          ...initial.nodes,
          hash_model: {
            ...initial.nodes.hash_model,
            runs: ["run_a", "run_target"],
          },
        },
        heads: [
          ...initial.heads,
          {
            ...initial.heads[0],
            run_id: "run_target",
            created_at: "2026-06-27T00:02:00Z",
          },
        ],
      };
      vi.spyOn(api, "fetchProjectForest")
        .mockResolvedValueOnce(initial)
        .mockResolvedValue(indexed);
      vi.spyOn(api, "getRunGraphHeadSet").mockResolvedValue({
        legacy: false,
        heads: [],
      } as never);
      mountHome("run_target");

      await waitFor(
        () => {
          expect(api.fetchProjectForest).toHaveBeenCalledTimes(2);
          expect(getByTestId("forest-head-run_target")).toHaveAttribute(
            "aria-pressed",
            "true",
          );
        },
        { timeout: 3000 },
      );
    });
  });
});

// ── v1.6.9 B1 — draft-execute rides the index-wait layer ──
//
// The bug: handleExecuteDraft used to remove the draft node + give up focus
// within a 4s budget the moment the execute POST returned. But the produced
// run is a background async job — a long run (honest-DID ~157s) is nowhere in
// the forest for minutes, so the draft vanished instantly and the user saw
// "nothing happened". The fix routes draft-execute through usePendingRun: the
// draft node STAYS on the canvas in "executing" state until the run actually
// indexes (then remove + focus + delete) or terminally fails (then mark
// failed). These tests drive the real drawer → Validate → Execute flow and
// then poll under fake timers, exactly as a long run behaves.
describe("manual rerun — terminal observation", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  async function flush(ms = 0) {
    await act(async () => {await vi.advanceTimersByTimeAsync(ms);});
  }

  async function submitManualChild(status: () => string, projectHome = false, deferredPost?: Promise<api.RerunResponseV1>) {
    let submitted = false;
    const source = forestResponse("hash_model");
    source.heads = source.heads.filter(head => head.run_id === "run_a");
    vi.spyOn(api, "fetchProjectForest").mockImplementation(async () => submitted ? forkedForestResponse() : source);
    vi.spyOn(api, "fetchRunDetail").mockImplementation(async (_root, runId) => ({
      status: runId === "run_child" ? status() : "completed",
      errors: {issues: runId === "run_child" && status() === "failed"
        ? [{severity: "BLOCKER", code: "WORKFLOW_FAILED", message: "'hac'"}] : []},
    }) as never);
    const submit = vi.spyOn(api, "rerunFromNode").mockImplementation(async () => {
      submitted = true;
      if (deferredPost) return deferredPost;
      return rerunReply();
    });
    const mounted = renderRunRoute(sourcePath, "run_a", projectHome);
    await flush();
    fireEvent.click(screen.getByRole("tab", { name: "Specification" }));
    fireEvent.change(screen.getByRole("combobox", {name: "Covariance"}), {target: {value: "robust"}});
    confirmOperationRerun();
    await flush();
    return {submit, ...mounted};
  }

  it.each([false, true])("does not let a draft POST replace the manual run owner (POST pending %s)", async deferred => {
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummaryFixture({draft_id: "d1", source_node_hash: "hash_model", source_op_node_id: "model:ols_1"})]);
    const execute = vi.spyOn(api, "executePipelineDraft").mockResolvedValue({
      run_id: "draft_child", focus: {run_id: "draft_child", poll: {rerun_from_op_node_id: "model:ols_1"}}, produced_lineage: {},
    } as never);
    let finish!: (response: api.RerunResponseV1) => void;
    const waiting = deferred ? new Promise<api.RerunResponseV1>(resolve => {finish = resolve;}) : undefined;
    const {submit} = await submitManualChild(() => "running", false, waiting);
    await act(async () => {submissionProbe.draft!.onExecute("d1");});
    await flush();
    expect(execute).not.toHaveBeenCalled();
    expect(submissionProbe.draft!.busy).toBe(true);
    if (deferred) await act(async () => {finish({run_id: "run_child", rerun_from: {op_node_id: "model:ols_1"}} as api.RerunResponseV1);});
    await flush(1000);
    expectContent("operation-rerun-receipt", "running");
    expect(submit).toHaveBeenCalledOnce();
  });

  it.each([false, true])("retains the source tab/edit and reports the actual failed child instead of completion (project home %s)", async projectHome => {
    const {submit} = await submitManualChild(() => "failed", projectHome);
    expect(document.getElementById("detail-drawer-title")).toHaveTextContent("Original OLS");
    expect(screen.queryByText(/Rerun completed/)).toBeNull();
    await flush(1000);
    expect(document.getElementById("detail-drawer-title")).toHaveTextContent("Original OLS");
    expect(screen.getByRole("combobox", {name: "Covariance"})).toHaveValue("robust");
    const receipt = getByTestId("operation-rerun-receipt");
    expect(receipt).toHaveAttribute("role", "alert");
    expect(receipt).toHaveTextContent("run_child");
    expect(receipt).toHaveTextContent("failed");
    expect(receipt).toHaveTextContent("WORKFLOW_FAILED: 'hac'");
    expect(within(receipt).getByRole("link", {name: "Open child run"})).toHaveAttribute("href", "/runs/run_child?project_root=%2Fproj&tab=overview");
    await flush(5000);
    expect(submit).toHaveBeenCalledOnce();
    expectNoTestId("operation-rerun-done");
  });

  it("keeps a child with unconfirmed status visible and openable after the shared retry budget", async () => {
    const {submit} = await submitManualChild(() => "running");
    vi.mocked(api.fetchRunDetail).mockRejectedValue(new Error("Status unavailable"));
    for (let index = 0; index < 30; index++) await flush(1000);
    const receipt = getByTestId("operation-rerun-receipt");
    expect(receipt).toHaveAttribute("role", "alert");
    expect(receipt).toHaveTextContent("unconfirmed");
    expect(receipt).toHaveTextContent("Status unavailable");
    expect(within(receipt).getByRole("link", {name: "Open child run"})).toBeInTheDocument();
    expect(screen.getByRole("combobox", {name: "Covariance"})).toHaveValue("robust");
    const polls = vi.mocked(api.fetchRunDetail).mock.calls.length;
    await flush(5000);
    expect(api.fetchRunDetail).toHaveBeenCalledTimes(polls);
    expect(submit).toHaveBeenCalledOnce();
    expectNoTestId("operation-rerun-done");
  });

  it("focuses the child only after its successful terminal status is confirmed", async () => {
    let status = "running";
    const {submit} = await submitManualChild(() => status);
    expect(document.getElementById("detail-drawer-title")).toHaveTextContent("Original OLS");
    await flush(1000);
    expect(document.getElementById("detail-drawer-title")).toHaveTextContent("Original OLS");
    expectContent("operation-rerun-receipt", "running");
    expect(getByTestId("operation-rerun-submit")).toBeDisabled();
    status = "completed";
    await flush(1000);
    expect(document.getElementById("detail-drawer-title")).toHaveTextContent("Child OLS");
    expect(getByTestId("forest-head-run_child")).toHaveAttribute("aria-pressed", "true");
    expect(submit).toHaveBeenCalledOnce();
  });
});

describe("draft execute — index-wait (v1.6.9 B1)", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  // A forest with ONE completed head (run_a) and NO child run — the produced
  // run is not yet indexed. Fresh object each call so a refetch changes the
  // forest reference (mirrors the live refetch loop).
  function soloForest(): HeadSetResponse {
    return {
      schema_version: 2,
      legacy: false,
      nodes: {
        hash_source: forestNodeFixture({
          id: "source:upload",
          kind: "dataset_stage",
          display_label: "Source",
          stage: "source",
          summary: null,
          trust: "ok",
          trust_reason: null,
          parent_stage_id: null,
          decision_points: [],
          node_hash: "hash_source",
          producing_stage: "source",
          cas_ref: null,
          runs: ["run_a"],
        }),
        hash_model: forestNodeFixture({
          id: "model:ols_1",
          kind: "model",
          display_label: "Original OLS",
          stage: "model",
          summary: null,
          trust: "ok",
          trust_reason: null,
          parent_stage_id: null,
          decision_points: [],
          node_hash: "hash_model",
          producing_stage: "model",
          cas_ref: null,
          runs: ["run_a"],
          editable: true,
          op_type: "ols",
          schema_id: "ols@v1",
          editable_schema_source: "run_inputs",
          editable_schema: [
            {
              kind: "select",
              key: "covariance",
              label: "Covariance",
              options: ["clustered", "robust"],
              value: "clustered",
            },
          ],
        }),
      },
      edges: [forestEdgeFixture({ source: "hash_source", target: "hash_model" })],
      heads: [
        forestHeadFixture({
          run_id: "run_a",
          head_node_hash: "hash_model",
          from_node: null,
          rerun_of: null,
          rerun_reason: null,
          status: "completed",
          created_at: "2026-06-27T00:00:00Z",
        }),
      ],
    };
  }

  function draftSummary(): api.PipelineDraftSummary {
    return draftSummaryFixture({
      draft_id: "d1",
      draft_hash: "h1",
      source_run_id: "run_a",
      source_model_node_id: "model:ols_1",
      source_op_node_id: "model:ols_1",
      source_node_hash: "hash_model",
      model_type: "ols",
    });
  }

  function draftGet(withNotebook = false): api.PipelineDraftResponse {
    const response: api.PipelineDraftResponse = {
      draft_hash: "h1",
      draft: draftFixture({
        draft_id: "d1",
        created_at: "t",
        updated_at: "t",
        created_from: runCreatedFromFixture({
          source_run_id: "run_a",
          source_node_hash: "hash_model",
          source_op_node_id: "model:ols_1",
        }),
        graph: {
          nodes: [modelDraftNodeFixture({ params: { y: "y", x: ["x"] }, status: "configured" })],
          edges: [],
        },
        default_execution_mode: "rerun_child",
      }),
    };
    if (withNotebook) {
      response.draft.notebook_provenance = {
        notebook_id: "nb_1",
        option_id: "opt_1",
        option_revision: "1",
      };
    }
    return response;
  }

  function validResult(): api.DraftValidationResult {
    return {
      ok: true,
      status: "valid",
      executable: true,
      checks: [],
      resolved_execution: { execution_mode: "rerun_child" },
      validated_execution_mode: "rerun_child",
      validated_draft_hash: "h1v",
      validated_at: "t",
    };
  }

  function execResult(): api.DraftExecutionResult {
    return {
      ok: true,
      run_id: "run_child",
      draft_id: "d1",
      executed_draft_hash: "h1v",
      execution_mode: "rerun_child",
      produced_lineage: {
        execution_mode: "rerun_child",
        rerun_from_op_node_id: "model:ols_1",
      },
      focus: {
        status: "pending_index",
        run_id: "run_child",
        poll: { rerun_from_op_node_id: "model:ols_1" },
      },
    };
  }

  async function flush(ms = 0) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }

  // Mount with the draft node pre-selected (its drawer open) and drive the real
  // drawer Validate → Execute buttons. Returns the api spies the tests assert on.
  async function mountAndExecute(opts: {
    forestBody: () => HeadSetResponse;
    runDetail: () => { status: string };
    notebookProvenance?: boolean;
  }) {
    const forestSpy = vi
      .spyOn(api, "fetchProjectForest")
      .mockImplementation(async () => opts.forestBody());
    vi.spyOn(api, "listPipelineDrafts").mockResolvedValue([draftSummary()]);
    vi.spyOn(api, "getPipelineDraft").mockResolvedValue(
      draftGet(opts.notebookProvenance),
    );
    vi.spyOn(api, "validatePipelineDraft").mockResolvedValue(validResult());
    const executeSpy = vi
      .spyOn(api, "executePipelineDraft")
      .mockResolvedValue(execResult());
    const deleteSpy = vi
      .spyOn(api, "deletePipelineDraft")
      .mockResolvedValue({ ok: true } as never);
    vi.spyOn(api, "fetchRunDetail").mockImplementation(
      async () => opts.runDetail() as never,
    );

    renderRunRoute("/?tab=lineage&tabs=draft:d1&active=draft:d1");

    // Flush the forest load + draft hydrate so the draft node mounts and its
    // drawer (pre-selected via the URL tab) renders.
    await flush();
    await flush();

    const draftNode = getByTestId("graph-node-lifecycle");
    expect(draftNode).toBeInTheDocument();

    // Validate → Execute (Execute is gated on the draft being valid).
    clickButton("Validate");
    await flush();
    clickButton("Execute");
    await flush();

    return { forestSpy, executeSpy, deleteSpy };
  }

  it("does not let a manual POST replace a pending draft owner", async () => {
    const {executeSpy} = await mountAndExecute({forestBody: soloForest, runDetail: () => ({status: "running"})});
    const manual = vi.spyOn(api, "rerunFromNode").mockResolvedValue({run_id: "manual_child", rerun_from: {op_node_id: "model:ols_1"}} as api.RerunResponseV1);
    await act(async () => {
      await expect(submissionProbe.rerun!.submitRerun({context: {
        operation_target: {owner_run_id: "run_a", op_node_id: "model:ols_1", node_hash: "hash_model"},
        selection: {}, ownership: {},
      } as never, opOverrides: {covariance: "robust"}})).rejects.toThrow(/another run/i);
    });
    expect(manual).not.toHaveBeenCalled();
    expect(executeSpy).toHaveBeenCalledOnce();
    await flush(1000);
    expect(getByTestId("graph-node-lifecycle")).toHaveAttribute("data-lifecycle", "pending");
  });

  it("keeps the draft node visible while the executed run is still running", async () => {
    const { deleteSpy } = await mountAndExecute({
      forestBody: soloForest, // never contains run_child
      runDetail: () => ({ status: "running" }),
    });

    // Poll well past the OLD 4s / 20×200ms focus budget.
    for (let i = 0; i < 6; i++) await flush(1000);

    const draftNode = getByTestId("graph-node-lifecycle");
    expect(draftNode).toBeInTheDocument();
    // Executing, NOT removed and NOT failed.
    expect(draftNode).toHaveAttribute("data-lifecycle", "pending");
    expect(deleteSpy).not.toHaveBeenCalled();
    // The run never indexed → no child head became active.
    expectNoTestId("forest-head-run_child");
  });

  it("reconciles a Notebook option when the Graph draft editor executes it", async () => {
    vi.spyOn(api, "waitForRunTerminal").mockResolvedValue({
      status: "completed",
    } as never);
    const completeSpy = vi
      .spyOn(notebookApi, "completeNotebookOptionExecution")
      .mockResolvedValue({} as never);

    await mountAndExecute({
      forestBody: soloForest,
      runDetail: () => ({ status: "completed" }),
      notebookProvenance: true,
    });

    await flush();
    expect(completeSpy).toHaveBeenCalledWith(
      "/proj",
      "nb_1",
      "opt_1",
      {
        run_id: "run_child",
      },
    );
  });

  it("removes the draft and focuses once the run indexes", async () => {
    let forestBody: () => HeadSetResponse = soloForest;
    let status = "running";
    const { deleteSpy } = await mountAndExecute({
      forestBody: () => forestBody(),
      runDetail: () => ({ status }),
    });

    // A couple of running polls: the draft is still there.
    await flush(1000);
    expectTestId("graph-node-lifecycle");

    // The run finishes and the forest index catches up.
    forestBody = forkedForestResponse; // now includes run_child / "Child OLS"
    status = "completed";
    await flush(1000); // poll → refetch → forest now has run_child → onIndexed
    // Extra flushes: onIndexed removes the draft + sets the pending focus, then
    // the WorkbenchShell pending-focus effect resolves + selects the produced
    // node. (waitFor is unusable here — fake timers never advance its poller.)
    await flush(200);
    await flush(200);

    // Draft node gone, produced run focused, best-effort cleanup fired.
    expectNoTestId("graph-node-lifecycle");
    expect(getByTestId("forest-head-run_child")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(document.getElementById("detail-drawer-title")?.textContent).toBe(
      "Child OLS",
    );
    expect(deleteSpy).toHaveBeenCalledWith("/proj", "d1");
  });

  it("bumps the rail-refresh token so the RUNS rail re-fetches when the executed run indexes", async () => {
    // v1.6.9 B1-4 — the container must signal the RUNS rail to refresh the moment
    // a pending run indexes (else the rail lags up to its 30s poll). A fetch-count
    // assertion is unusable here: useForestData.refetch() flips loading→true on
    // every poll, so the container flashes <Loading/> and remounts the whole shell
    // (rail included), meaning the rail already re-fetches /runs on every poll
    // regardless of this wiring. So we assert the container's own responsibility
    // directly — the RailRefreshContext token it hands the rail must increment on
    // index. RunHistoryRail is mocked (top of file) to the real component plus a
    // token probe; without the wiring the token stays 0 and this fails.
    railTokenProbe.tokens.length = 0;
    let forestBody: () => HeadSetResponse = soloForest;
    let status = "running";
    await mountAndExecute({
      forestBody: () => forestBody(),
      runDetail: () => ({ status }),
    });

    await flush();
    fireEvent.click(screen.getByRole("tab", { name: "Runs" }));
    const tokenBeforeIndex = Math.max(0, ...railTokenProbe.tokens);
    expect(tokenBeforeIndex).toBe(0);

    // The run finishes and the forest index catches up → onIndexed → token bump.
    forestBody = forkedForestResponse;
    status = "completed";
    await flush(1000); // poll → refetch → forest now has run_child → onIndexed
    await flush(200);
    await flush(200);

    const tokenAfterIndex = Math.max(0, ...railTokenProbe.tokens);
    expect(tokenAfterIndex).toBeGreaterThan(tokenBeforeIndex);
  });

  it("marks the draft failed when the run terminally fails", async () => {
    const { deleteSpy } = await mountAndExecute({
      forestBody: soloForest,
      runDetail: () => ({ status: "failed" }),
    });

    await flush(1000); // poll → fetchRunDetail failed → onFailed

    const draftNode = getByTestId("graph-node-lifecycle");
    // Marked failed on the canvas — NOT silently removed.
    expect(draftNode).toBeInTheDocument();
    expect(draftNode).toHaveAttribute("data-lifecycle", "failed");
    expect(deleteSpy).not.toHaveBeenCalled();
  });
});
