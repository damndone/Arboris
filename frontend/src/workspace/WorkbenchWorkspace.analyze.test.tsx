import { clickButton, getButton } from "../fixtures/testControls";
import type { ReactNode } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ForestContextValue } from "../workbench/ForestContext";
import type { WorkspaceShellProps } from "./WorkspaceShell";
import * as dataApi from "../dataView/dataViewApi";
import * as manualApi from "../manual/manualApi";
import { WorkbenchWorkspace } from "./WorkbenchWorkspace";

const context = vi.hoisted(() => ({
  selectedKey: null as string | null,
  forest: null as ForestContextValue | null,
}));

vi.mock("../workbench/WorkbenchStateProvider", () => ({
  useWorkbench: () => ({ state: { view: "graph", selectedKey: context.selectedKey },
    dispatch: { setView: vi.fn(), selectByCanvasClick: vi.fn() } }),
}));
vi.mock("../workbench/ForestContext", () => ({ useForest: () => context.forest }));
vi.mock("../lineage/LineageContext", () => ({
  useLineage: () => ({ model: { nodes: [], edges: [], legacy: false, runId: "merged-forest-hash" } }),
}));
vi.mock("./WorkspaceTopbar", () => ({ WorkspaceTopbar: ({ actions }: { actions: ReactNode }) => <header>{actions}</header> }));
vi.mock("./WorkspaceShell", () => ({ WorkspaceShell: ({ topbar, map, stage }: WorkspaceShellProps) => <>{topbar(undefined as never)}{map("graph")}{stage}</> }));
vi.mock("./TimelinePanel", () => ({
  useTimeline: () => ({ value: null, error: null, refresh: vi.fn() }),
  timelineSummary: () => "", ProjectTimeline: () => null,
}));
vi.mock("../manual/manualApi", async (original) => ({
  ...await original<typeof manualApi>(), catalog: vi.fn(), execute: vi.fn(),
}));
vi.mock("../dataView/dataViewApi", () => ({ listDatasets: vi.fn(), fetchDatasetPage: vi.fn() }));

beforeEach(() => {
  vi.clearAllMocks();
  context.selectedKey = "eight-row-hash::stage:cleaned";
  context.forest = {
    activeRunId: "six-row-head", setActiveRunId: vi.fn(),
    forest: {
      nodes: [
        { nodeKey: "eight-row-hash::stage:cleaned", opNodeId: "stage:cleaned", kind: "dataset_stage", runs: ["eight-row-source"] },
        { nodeKey: "six-row-hash::stage:cleaned", opNodeId: "stage:cleaned", kind: "dataset_stage", runs: ["six-row-head"] },
      ],
      heads: [{ runId: "six-row-head" }, { runId: "eight-row-source" }], edges: [],
    },
  } as unknown as ForestContextValue;
  vi.mocked(dataApi.listDatasets).mockResolvedValue([
    { node_id: "stage:raw", label: "Raw input data" },
    { node_id: "stage:cleaned", label: "Cleaned data" },
  ] as never);
  vi.mocked(dataApi.fetchDatasetPage).mockImplementation(async (_root, run, node) => ({
    run_id: run, node_id: node, artifact_id: `${run}/${node === "stage:raw" ? "raw.csv" : "cleaned.parquet"}`, columns: ["x"],
  }) as never);
  vi.mocked(manualApi.catalog).mockResolvedValue({ catalog_version: "workbench.operations/v1", operations: [], total: 0 });
});
afterEach(cleanup);

function workspace(runId = "six-row-head", stagePanel: ReactNode = null) {
  return <MemoryRouter><WorkbenchWorkspace runId={runId} projectRoot="/test"
    stageTabs={null} stagePanel={stagePanel} stagePanelKind={null} reportFocusRequest={0}
    onOpenSettings={vi.fn()} overlays={null} /></MemoryRouter>;
}

it("opens global Analyze on the selected dataset's owner and logical node, not the active head or forest hash", async () => {
  render(workspace());
  clickButton("Add step");
  await waitFor(() => expect(dataApi.listDatasets).toHaveBeenCalledWith("/test", "eight-row-source"));
  await waitFor(() => expect(screen.getByLabelText("Analysis target")).toHaveValue("1"));
  expect(manualApi.catalog).toHaveBeenLastCalledWith("/test", {
    kind: "dataset_node", run_id: "eight-row-source", node_id: "stage:cleaned", artifact_id: "eight-row-source/cleaned.parquet",
  });
  expect(dataApi.listDatasets).not.toHaveBeenCalledWith("/test", "six-row-head");
  expect(manualApi.execute).not.toHaveBeenCalled();
});

it("preserves the head's normal default when no node is selected", async () => {
  context.selectedKey = null;
  render(workspace());
  clickButton("Add step");
  await waitFor(() => expect(screen.getByLabelText("Analysis target")).toHaveValue("0"));
  expect(manualApi.catalog).toHaveBeenLastCalledWith("/test", {
    kind: "dataset_node", run_id: "six-row-head", node_id: "stage:raw", artifact_id: "six-row-head/raw.csv",
  });
});

it("does not substitute head data when the explicit graph selection no longer exists", async () => {
  context.selectedKey = "removed-node-hash";
  render(workspace());
  clickButton("Add step");
  expect(await screen.findByRole("alert")).toHaveTextContent(/selected.*unavailable/i);
  expect(dataApi.listDatasets).not.toHaveBeenCalled();
  expect(manualApi.execute).not.toHaveBeenCalled();
});

it("keeps the selected dataset unbound when the owner no longer exposes that node", async () => {
  vi.mocked(dataApi.listDatasets).mockResolvedValue([{ node_id: "stage:raw", label: "Raw input data" }] as never);
  render(workspace());
  clickButton("Add step");
  expect(await screen.findByRole("alert")).toHaveTextContent(/selected.*unavailable/i);
  expect(screen.getByLabelText("Analysis target")).toHaveValue("");
  expect(manualApi.catalog).not.toHaveBeenCalledWith("/test", expect.objectContaining({ node_id: "stage:raw" }));
  expect(manualApi.execute).not.toHaveBeenCalled();
});

it("captures the current selection each time Analyze is reopened", async () => {
  const view = render(workspace());
  clickButton("Add step");
  await waitFor(() => expect(screen.getByLabelText("Analysis target")).toHaveValue("1"));
  clickButton("Close Add step");
  context.selectedKey = "six-row-hash::stage:cleaned";
  view.rerender(workspace());
  clickButton("Add step");
  await waitFor(() => expect(manualApi.catalog).toHaveBeenLastCalledWith("/test", {
    kind: "dataset_node", run_id: "six-row-head", node_id: "stage:cleaned", artifact_id: "six-row-head/cleaned.parquet",
  }));
});

it("offers Show details only while the folded details are what it would open", async () => {
  render(workspace("six-row-head", <p>Details</p>));
  expect(screen.queryByRole("button", { name: "Show details" })).toBeNull();
  clickButton("Fold the details");
  getButton("Show details");
  clickButton("Add step");
  await waitFor(() => expect(screen.getByLabelText("Analysis target")).toHaveValue("1"));
  expect(screen.queryByRole("button", { name: "Show details" })).toBeNull();
  clickButton("Close Add step");
  clickButton("Show details");
  expect(screen.getByText("Details")).toBeInTheDocument();
});

it("Add step waits for a run: a project with only an unrun draft cannot open it", () => {
  render(workspace("draft:genesis_d1"));
  const addStep = getButton("Add step");
  expect(addStep).toBeDisabled();
  expect(addStep).toHaveAttribute("title", "Run the new analysis first");
  expect(screen.queryByRole("region", { name: "Add step operations" })).toBeNull();
});

const fitted = (nodes: object[], status = "completed") => ({
  request_id: "fit", status, steps: [{ step_id: "fit", operation_id: "model.genesis", status, node_refs: nodes, artifact_refs: [] }],
  expected_effect: [], risks: [],
});

async function runOneStep(outcome: object) {
  vi.mocked(manualApi.catalog).mockResolvedValue({ catalog_version: "workbench.operations/v1", total: 1, operations: [{
    id: "test.example", name: "Example", category: "test", summary: "Example test", execution: { kind: "workflow" },
    spec_schema: { type: "object", properties: {} }, availability: { status: "available" },
  }] } as never);
  vi.mocked(manualApi.execute).mockResolvedValue(outcome as never);
  render(workspace());
  clickButton("Add step");
  fireEvent.click(await screen.findByRole("button", { name: /^Example$/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Preview analysis" }));
  await waitFor(() => expect(manualApi.execute).toHaveBeenCalled());
}

it("makes the model just fitted the current run, so Tables and Report open on it", async () => {
  await runOneStep(fitted([{ run_id: "new-fit", node_id: "model:ols_1", model: true }]));
  await waitFor(() => expect(context.forest?.setActiveRunId).toHaveBeenCalledWith("new-fit"));
});

it("keeps the current run when a step fits no model or fails", async () => {
  await runOneStep(fitted([{ run_id: "failed-fit", node_id: "model:ols_1", model: true }], "failed"));
  expect(context.forest?.setActiveRunId).not.toHaveBeenCalled();
});
