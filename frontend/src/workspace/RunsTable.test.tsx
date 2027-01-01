import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, expect, test, vi } from "vitest";
import { RunsTable } from "./RunsTable";
import { RailRefreshContext } from "../workbench/RailRefreshContext";
import { cancelRun, fetchRunDetail, fetchRuns } from "../api";
import { runDetailFixture } from "../apiFixtures";

vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), fetchRuns: vi.fn(), cancelRun: vi.fn(), fetchRunDetail: vi.fn() }));
const map = vi.hoisted(() => ({ setActiveRunId: vi.fn(), selectByCanvasClick: vi.fn(), setView: vi.fn(), heads: [] as { runId: string }[] }));
vi.mock("../workbench/ForestContext", () => ({ useForest: () => ({
  activeRunId: "new",
  setActiveRunId: map.setActiveRunId,
  forest: { heads: map.heads, nodes: [{ kind: "model", nodeKey: "old-model", title: "OLS", runs: ["old"] }] },
}) }));
vi.mock("../workbench/WorkbenchStateProvider", () => ({ useWorkbenchOptional: () => ({ dispatch: map }) }));

function Probe() {
  const location = useLocation();
  return <output data-testid="location">{location.pathname}{location.search}</output>;
}
function mount(token = 0) {
  return render(<MemoryRouter initialEntries={["/p/x/graph?view=table"]}>
    <RailRefreshContext.Provider value={token}><RunsTable projectRoot="/proj" /></RailRefreshContext.Provider>
    <Probe />
  </MemoryRouter>);
}
beforeEach(() => {
  map.heads = [];
  vi.mocked(fetchRuns).mockReset();
  vi.mocked(cancelRun).mockReset();
  vi.mocked(fetchRuns).mockResolvedValue({ runs: [
    runDetailFixture({ run_id: "old", y: "wage", x: ["educ", "age"], started_at: "2026-10-19T01:00:00Z", status: "completed" }),
    runDetailFixture({ run_id: "new", started_at: "2026-10-21T01:00:00Z", status: "completed" }),
    runDetailFixture({ run_id: "" }),
  ] });
});
test("shows the complete history and count without a link that returns to the same map", async () => {
  mount();
  const rows = await screen.findAllByTestId(/^ws-run-/);
  expect(rows.map(row => row.dataset.testid)).toEqual(["ws-run-new", "ws-run-old"]);
  expect(rows[0]).toHaveAttribute("aria-current", "true");
  expect(rows[0]).toHaveTextContent("completed");
  expect(rows[1]).toHaveTextContent("wage on educ, age");
  expect(screen.getByRole("button", { name: /^All/ })).toHaveTextContent("All 2");
  expect(screen.queryByText("new", { exact: true })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Analysis 2" }));
  expect(screen.getByText("new", { exact: true })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "View all runs" })).not.toBeInTheDocument();
});
test("switching runs preserves the view and project without a model call", async () => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Show on map" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/runs/old?project_root=%2Fproj&tab=lineage&view=table");
});
test("a run on the map is shown there with its own model selected", async () => {
  map.heads = [{ runId: "old" }];
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Show on map" }));
  expect(map.setView).toHaveBeenCalledWith("graph");
  expect(map.selectByCanvasClick).toHaveBeenCalledWith("old-model");
  expect(map.setActiveRunId).toHaveBeenCalledWith("old");
});
test("surfaces loading, empty history and fetch failures", async () => {
  vi.mocked(fetchRuns).mockResolvedValue({ runs: [] });
  mount();
  expect(screen.getByText("Loading runs…")).toBeInTheDocument();
  expect(await screen.findByText(/No runs yet/)).toBeInTheDocument();
});
test("keeps fetch failures visible", async () => {
  vi.mocked(fetchRuns).mockRejectedValue(new Error("history unavailable"));
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("history unavailable");
});
test("refreshes immediately after a newly indexed run without waiting for polling", async () => {
  const renderTree = (token: number) => <MemoryRouter><RailRefreshContext.Provider value={token}>
    <RunsTable projectRoot="/proj" />
  </RailRefreshContext.Provider></MemoryRouter>;
  const { rerender } = render(renderTree(0));
  await screen.findByTestId("ws-run-new");
  expect(fetchRuns).toHaveBeenCalledTimes(1);
  vi.mocked(fetchRuns).mockResolvedValue({ runs: [runDetailFixture({ run_id: "indexed" })] });
  rerender(renderTree(1));
  await waitFor(() => expect(fetchRuns).toHaveBeenCalledTimes(2));
  expect(await screen.findByTestId("ws-run-indexed")).toBeInTheDocument();
});
test("a stopped run reads Stopping until the worker leaves running, then the row updates", async () => {
  const busy = (status: string) => ({ runs: [
    runDetailFixture({ run_id: "busy", started_at: "2026-10-22T01:00:00Z", status }),
    runDetailFixture({ run_id: "new", started_at: "2026-10-21T01:00:00Z", status: "completed" }),
  ] });
  vi.mocked(fetchRuns).mockResolvedValue(busy("running"));
  vi.mocked(cancelRun).mockResolvedValue({ run_id: "busy", status: "cancelling" });
  mount();
  const stop = await screen.findByRole("button", { name: "Stop" });
  expect(screen.getByTestId("ws-run-busy")).toContainElement(stop);
  expect(screen.getByTestId("ws-run-new")).not.toHaveTextContent("Stop");
  fireEvent.click(stop);
  expect(cancelRun).toHaveBeenCalledWith("/proj", "busy");
  expect(await screen.findByRole("button", { name: "Stopping…" })).toBeDisabled();
  await waitFor(() => expect(fetchRuns).toHaveBeenCalledTimes(2));
  vi.mocked(fetchRuns).mockResolvedValue(busy("interrupted"));
  await waitFor(() => expect(screen.getByTestId("ws-run-busy")).toHaveTextContent("interrupted"), { timeout: 5_000 });
  expect(screen.queryByRole("button", { name: /Stop/ })).not.toBeInTheDocument();
}, 10_000);
test("a refused stop stays visible", async () => {
  vi.mocked(fetchRuns).mockResolvedValue({ runs: [runDetailFixture({ run_id: "busy", status: "running" })] });
  vi.mocked(cancelRun).mockRejectedValue(new Error("worker unavailable"));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The run could not be stopped: worker unavailable");
  expect(await screen.findByRole("button", { name: "Stop" })).toBeEnabled();
});
test("a failed run says why, and the list narrows by status", async () => {
  const issue = { severity: "BLOCKER", code: "MODEL_FIT_FAILED", message: "The data has no variation. Try another column." };
  vi.mocked(fetchRuns).mockResolvedValue({ runs: [
    runDetailFixture({ run_id: "bad", y: "wage", x: ["educ"], started_at: "2026-10-22T01:00:00Z", status: "failed" }),
    runDetailFixture({ run_id: "new", started_at: "2026-10-21T01:00:00Z", status: "completed" }),
  ] });
  vi.mocked(fetchRunDetail).mockResolvedValue(runDetailFixture({ run_id: "bad", status: "failed", errors: { issues: [issue] } as never }));
  mount();
  expect(await screen.findByText("The data has no variation.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /^Failed/ }));
  expect(screen.getByTestId("ws-run-bad")).toBeInTheDocument();
  expect(screen.queryByTestId("ws-run-new")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Analysis 2" }));
  expect(screen.getByText(/Try another column/)).toBeInTheDocument();
});
