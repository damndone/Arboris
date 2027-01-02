import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { fetchRunDetail, fetchRuns } from "../../api";
import { runDetailFixture } from "../../apiFixtures";
import type { ForestViewModel } from "../../lineage/api/graphViewTypes";
import { ForestContext } from "../ForestContext";
import { ProjectOverview } from "./ProjectOverview";

const dispatch = vi.hoisted(() => ({ setView: vi.fn(), selectByCanvasClick: vi.fn() }));
vi.mock("../../api", async (original) => ({ ...await original<typeof import("../../api")>(), fetchRuns: vi.fn(), fetchRunDetail: vi.fn() }));
vi.mock("../WorkbenchStateProvider", () => ({ useWorkbenchOptional: () => ({ dispatch }) }));

const forest = {
  heads: [{ runId: "good", createdAt: "2026-12-23T10:00:00Z" }],
  nodes: [
    { kind: "dataset_stage", opNodeId: "stage:raw", nodeKey: "raw", title: "Raw", summary: "Raw: 500 rows × 4 cols", runs: ["good"], cardPreview: { title: "wages.csv", lines: [] } },
    { kind: "model", nodeKey: "model-key", title: "ols", runs: ["good"], cardPreview: { title: "OLS", lines: ["n=500 · y=wage"] } },
  ],
} as unknown as ForestViewModel;

const setActiveRunId = vi.fn();
const show = () => render(
  <MemoryRouter>
    <ForestContext.Provider value={{ forest, activeRunId: "good", setActiveRunId }}>
      <ProjectOverview projectRoot="/p" forest={forest}><p>Other projects</p></ProjectOverview>
    </ForestContext.Provider>
  </MemoryRouter>,
);

beforeEach(() => vi.clearAllMocks());

it("shows the project's counts, newest result, earlier analyses with their failures, and data", async () => {
  vi.mocked(fetchRuns).mockResolvedValue({ runs: [
    runDetailFixture({ run_id: "broken", y: "wage", x: ["educ"], started_at: "2026-12-23T11:00:00Z", status: "failed" }),
    runDetailFixture({ run_id: "good", y: "wage", x: ["educ"], started_at: "2026-12-23T10:00:00Z" }),
  ] });
  vi.mocked(fetchRunDetail).mockResolvedValue(runDetailFixture({
    run_id: "broken", errors: { issues: [{ severity: "BLOCKER", code: "X", message: "Not full rank. Drop a column." }] } as never,
  }));
  show();
  expect(await screen.findByTestId("workbench-home-latest")).toHaveTextContent("OLS");
  expect(screen.getByTestId("workbench-home-facts")).toHaveTextContent(/Analyses2.*Datasets1.*Failed1/);
  expect(await screen.findByText("Not full rank.")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Tables" }));
  expect(dispatch.setView).toHaveBeenLastCalledWith("table");
  expect(setActiveRunId).toHaveBeenLastCalledWith("good");
  fireEvent.click(screen.getByRole("button", { name: "Show on map" }));
  expect(dispatch.selectByCanvasClick).toHaveBeenLastCalledWith("model-key");
  fireEvent.click(screen.getByRole("button", { name: /wages.csv/ }));
  expect(dispatch.setView).toHaveBeenLastCalledWith("data");
});

it("holds what follows until the runs are in, so nothing below them moves", async () => {
  let answer = (_: Awaited<ReturnType<typeof fetchRuns>>) => {};
  vi.mocked(fetchRuns).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  show();
  expect(screen.getByRole("status")).toHaveTextContent("Loading analyses");
  expect(screen.queryByText("Other projects")).toBeNull();
  answer({ runs: [] });
  expect(await screen.findByText("Other projects")).toBeInTheDocument();
});

it("stays out of the way before the first analysis, and says when the list cannot be read", async () => {
  vi.mocked(fetchRuns).mockResolvedValueOnce({ runs: [] });
  const empty = show();
  await vi.waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  expect(screen.queryByTestId("workbench-home-facts")).toBeNull();
  expect(screen.getByText("Other projects")).toBeInTheDocument();
  empty.unmount();
  vi.mocked(fetchRuns).mockRejectedValue(new Error("offline"));
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("offline");
  expect(screen.getByText("Other projects")).toBeInTheDocument();
});
