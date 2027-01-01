import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { DatasetVariable } from "./dataViewApi";

const api = {
  listDatasets: vi.fn(),
  fetchDatasetPage: vi.fn(),
  fetchDatasetVariables: vi.fn(),
  previewMissing: vi.fn(),
  saveMetadata: vi.fn(),
};

const fetchRunDetail = vi.fn();

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchRunDetail: (...args: unknown[]) => fetchRunDetail(...args),
}));

vi.mock("./dataViewApi", () => ({
  listDatasets: (...args: unknown[]) => api.listDatasets(...args),
  fetchDatasetPage: (...args: unknown[]) => api.fetchDatasetPage(...args),
  fetchDatasetVariables: (...args: unknown[]) => api.fetchDatasetVariables(...args),
  previewMissing: (...args: unknown[]) => api.previewMissing(...args),
  saveMetadata: (...args: unknown[]) => api.saveMetadata(...args),
}));

import { WorkspaceCommandsContext } from "../workspace/workspaceCommands";
import { DataView } from "./DataView";
import { buildMetadataPatch } from "./VariableView";
import { ForestContext } from "../workbench/ForestContext";

const variables: DatasetVariable[] = [
  {
    position: 1, name: "educ", type: "numeric", dtype: "float64", missing: 0,
    declared_missing_matches: 1, unique: 5, variable_label: "受教育年限", value_labels: {},
    measurement_level: null, user_missing_values: [-99], min: 9, max: 16, mean: 12,
  },
  {
    position: 2, name: "region", type: "numeric", dtype: "float64", missing: 0,
    declared_missing_matches: 0, unique: 3, variable_label: null,
    value_labels: { "1": "北方", "2": "南方" }, measurement_level: "nominal", user_missing_values: [],
  },
];

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  fetchRunDetail.mockReset();
  fetchRunDetail.mockResolvedValue({ status: "completed" });
  api.previewMissing.mockResolvedValue({ educ: { count: 1, rows: [1] } });
  api.listDatasets.mockResolvedValue([
    { node_id: "stage:raw", label: "Raw input data", stage: "source", parent_stage_id: null },
    { node_id: "stage:cleaned", label: "Cleaned data", stage: "clean", parent_stage_id: null },
  ]);
  api.fetchDatasetVariables.mockResolvedValue({ run_id: "r1", node_id: "stage:raw", artifact_id: "a", total_rows: 2, variables });
  api.fetchDatasetPage.mockResolvedValue({
    run_id: "r1", node_id: "stage:raw", artifact_id: "a", columns: ["educ", "region"], total_rows: 2,
    offset: 0, row_numbers: [1, 2], rows: [{ educ: -99, region: 2 }, { educ: 12, region: 1 }],
  });
});

function renderView(setActiveRunId = vi.fn()) {
  render(
    <ForestContext.Provider
      value={{ forest: { heads: [], nodes: [] } as never, activeRunId: "r1", setActiveRunId, refetch: vi.fn() }}
    >
      <DataView projectRoot="/p" />
    </ForestContext.Provider>,
  );
  return setActiveRunId;
}

describe("DataView", () => {
  it("only offers the displayed dataset, never a stale source, for model fitting", async () => {
    const fitModel = vi.fn();
    api.fetchDatasetVariables.mockImplementation(async (_root, run_id, node_id) => ({
      run_id, node_id, artifact_id: node_id + ".csv", variables, total_rows: 2,
    }));
    render(<WorkspaceCommandsContext.Provider value={{ analyze: vi.fn(), showAgent: vi.fn(), fitModel }}>
      <DataView projectRoot="/p" runId="r1" />
    </WorkspaceCommandsContext.Provider>);
    await screen.findByTestId("data-grid");
    fireEvent.change(screen.getByLabelText("Dataset"), { target: { value: "stage:cleaned" } });
    const button = screen.getByRole("button", { name: "Run a model" });
    expect(button).toBeDisabled();
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(fitModel).toHaveBeenCalledWith({
      kind: "dataset_node", run_id: "r1", node_id: "stage:cleaned", artifact_id: "stage:cleaned.csv",
    });
  });

  it("shows stored values, marks declared missing codes and toggles value labels", async () => {
    renderView();
    const grid = await screen.findByTestId("data-grid");
    const cells = within(grid).getAllByRole("cell");
    const coded = cells.find((cell) => cell.textContent === "-99");
    expect(coded).toHaveAttribute("data-declared-missing", "true");
    expect(within(grid).queryByText("南方")).toBeNull();
    fireEvent.click(screen.getByLabelText("Show value labels"));
    expect(within(grid).getByText("南方")).toBeTruthy();
  });

  it("aligns a numeric variable by its type, also where long digits arrive as text", async () => {
    api.fetchDatasetPage.mockResolvedValue({
      run_id: "r1", node_id: "stage:raw", artifact_id: "a", columns: ["educ"], total_rows: 2,
      offset: 0, row_numbers: [1, 2], rows: [{ educ: "9007199254740993" }, { educ: 12 }],
    });
    renderView();
    const grid = await screen.findByTestId("data-grid");
    expect(within(grid).getByText("9007199254740993")).toHaveAttribute("data-numeric", "true");
    expect(within(grid).getByText("12")).toHaveAttribute("data-numeric", "true");
  });

  it("sorts for viewing through the server", async () => {
    renderView();
    await screen.findByTestId("data-grid");
    fireEvent.click(screen.getByRole("button", { name: "educ" }));
    await waitFor(() =>
      expect(api.fetchDatasetPage).toHaveBeenLastCalledWith("/p", "r1", "stage:raw", {
        offset: 0, limit: 100, sortBy: "educ", descending: false,
      }),
    );
  });

  it("reviews metadata edits, saves them as a new run and switches to it", async () => {
    api.saveMetadata.mockResolvedValue({ source_run_id: "r1", run_id: "r2", status: "running" });
    const setActiveRunId = renderView();
    await screen.findByTestId("data-grid");
    fireEvent.click(screen.getByRole("tab", { name: "Variable View" }));
    fireEvent.change(await screen.findByLabelText("Label of region"), { target: { value: "地区" } });
    fireEvent.change(screen.getByLabelText("Missing codes of educ"), { target: { value: "-99, 900..999" } });
    fireEvent.click(screen.getByRole("button", { name: "Review changes (2)" }));
    expect(await screen.findByText(/1 matching row.*1/)).toBeInTheDocument();
    expect(api.previewMissing).toHaveBeenCalledWith("/p", "r1", { educ: [-99, { low: 900, high: 999 }] }, { educ: "numeric" });
    expect(screen.getByTestId("variable-view-review").textContent).toContain("region · Label: — → 地区");
    fireEvent.click(screen.getByRole("button", { name: "Save as new run" }));
    await waitFor(() => expect(setActiveRunId).toHaveBeenCalledWith("r2"));
    expect(api.saveMetadata).toHaveBeenCalledWith("/p", "r1", {
      variable_labels: { region: "地区" },
      user_missing_values: { educ: [-99, { low: 900, high: 999 }] },
    });
  });

  it("blocks saving malformed input", async () => {
    renderView();
    await screen.findByTestId("data-grid");
    fireEvent.click(screen.getByRole("tab", { name: "Variable View" }));
    fireEvent.change(await screen.findByLabelText("Value labels of region"), { target: { value: "1 North" } });
    expect(screen.getByRole("alert").textContent).toContain("value = label");
    expect(screen.getByRole("button", { name: /Review changes/ })).toBeDisabled();
  });

  it("makes room for a full integer missing code without keeping the summary on one line", async () => {
    const style = document.createElement("style");
    style.textContent = readFileSync("src/dataView/dataView.css", "utf8");
    document.head.append(style);
    try {
      renderView();
      await screen.findByTestId("data-grid");
      fireEvent.click(screen.getByRole("tab", { name: "Variable View" }));
      const input = await screen.findByLabelText("Missing codes of educ");
      const digits = String(2n ** 64n - 1n);
      fireEvent.change(input, { target: { value: digits } });
      expect(input).toHaveValue(digits);
      const width = getComputedStyle(input.closest("td")!).minWidth;
      expect(width).toMatch(/ch$/);
      expect(parseFloat(width)).toBeGreaterThan(digits.length);
      const summary = getComputedStyle(screen.getByText(/1 coded missing/));
      expect(summary.whiteSpace).toBe("normal");
      expect(summary.minWidth).toMatch(/ch$/);
      expect(parseFloat(summary.minWidth)).toBeGreaterThan(digits.length);
      expect(getComputedStyle(screen.getByLabelText("Measure of educ")).width).toBe("auto");
      fireEvent.click(screen.getByRole("button", { name: "Review changes (1)" }));
      expect(screen.getByTestId("variable-view-review")).toHaveTextContent(digits);
      expect(await screen.findByText(/1 matching row.*1/)).toBeInTheDocument();
    } finally {
      style.remove();
    }
  });
});

describe("buildMetadataPatch", () => {
  it("keeps text literal through review including codes that look like ranges and dates", () => {
    const variable: DatasetVariable = { ...variables[0], type: "string", dtype: "object", user_missing_values: [] };
    for (const missing of ["007", "-09", "7.0", "1e2", "900..999", "9007199254740993.0", "2026-12-01"]) {
      const { patch, changes } = buildMetadataPatch([variable], {
        educ: { label: "受教育年限", values: "", level: "", missing },
      });
      expect(patch).toEqual({ user_missing_values: { educ: [missing] } });
      expect(changes[0].to).toBe(missing);
    }
  });

  it("does not enable a save on a failed review or a stale review", async () => {
    api.previewMissing.mockRejectedValueOnce(new Error("Check the raw type of educ."));
    renderView();
    await screen.findByTestId("data-grid");
    fireEvent.click(screen.getByRole("tab", { name: "Variable View" }));
    fireEvent.change(await screen.findByLabelText("Missing codes of educ"), { target: { value: "7" } });
    fireEvent.click(screen.getByRole("button", { name: "Review changes (1)" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("raw type of educ");
    expect(screen.getByRole("button", { name: "Save as new run" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Missing codes of educ"), { target: { value: "8" } });
    expect(screen.queryByTestId("variable-view-review")).toBeNull();
    expect(api.saveMetadata).not.toHaveBeenCalled();
  });

  it("emits null to remove a declaration and ignores untouched variables", () => {
    const { patch, changes } = buildMetadataPatch(variables, {
      educ: { label: "受教育年限", values: "", level: "", missing: "" },
      region: { label: "", values: "1 = 北方; 2 = 南方", level: "ordinal", missing: "" },
    });
    expect(patch).toEqual({
      user_missing_values: { educ: null },
      measurement_level: { region: "ordinal" },
    });
    expect(changes).toHaveLength(2);
  });
});

describe("DataView on a run that is still running", () => {
  it("waits for the run to finish before loading its datasets", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fetchRunDetail.mockReset();
    fetchRunDetail
      .mockResolvedValueOnce({ status: "running" })
      .mockResolvedValueOnce({ status: "completed" });
    renderView();
    expect(await screen.findByTestId("data-view-running")).toBeTruthy();
    expect(api.listDatasets).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(1600));
    expect(await screen.findByTestId("data-grid")).toBeTruthy();
    expect(api.listDatasets).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });
});

describe("DataView switching to a new, running run", () => {
  it("hides data from the previous project even if the new project uses the same run id", async () => {
    const { rerender } = render(<DataView projectRoot="/one" runId="r1" />);
    await screen.findByTestId("data-grid");
    fetchRunDetail.mockResolvedValue({ status: "running" });
    rerender(<DataView projectRoot="/two" runId="r1" />);
    await screen.findByTestId("data-view-running");
    expect(screen.queryByTestId("data-grid")).toBeNull();
    expect(screen.getByRole("button", { name: "Export" })).toBeDisabled();
    expect(api.listDatasets).toHaveBeenCalledTimes(1);
  });

  it("stops polling an incomplete run without offering an export", async () => {
    fetchRunDetail.mockResolvedValue({ status: "PERSISTENCE_INCOMPLETE" });
    renderView();
    await waitFor(() => expect(fetchRunDetail).toHaveBeenCalled());
    expect(screen.getByRole("alert")).toHaveTextContent(/incomplete/i);
    expect(screen.queryByTestId("data-view-running")).toBeNull();
    expect(api.listDatasets).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Export" })).toBeDisabled();
  });

  it("does not request the new run's data before it finishes", async () => {
    api.saveMetadata.mockResolvedValue({ source_run_id: "r1", run_id: "r2", status: "running" });
    fetchRunDetail.mockImplementation(async (_root: string, runId: string) => ({
      status: runId === "r1" ? "completed" : "running",
    }));
    const refetch = vi.fn();
    function Harness() {
      const [active, setActive] = useState("r1");
      return (
        <ForestContext.Provider
          value={{ forest: { heads: [], nodes: [] } as never, activeRunId: active, setActiveRunId: setActive, refetch }}
        >
          <DataView projectRoot="/p" />
        </ForestContext.Provider>
      );
    }
    render(<Harness />);
    await screen.findByTestId("data-grid");
    fireEvent.click(screen.getByRole("tab", { name: "Variable View" }));
    fireEvent.change(await screen.findByLabelText("Label of region"), { target: { value: "地区" } });
    fireEvent.click(screen.getByRole("button", { name: "Review changes (1)" }));
    fireEvent.click(screen.getByRole("button", { name: "Save as new run" }));
    expect(await screen.findByTestId("data-view-running")).toBeTruthy();
    expect(screen.queryByLabelText("Label of region")).toBeNull();
    const requestedRuns = [...api.listDatasets.mock.calls, ...api.fetchDatasetVariables.mock.calls].map((call) => call[1]);
    expect(requestedRuns).not.toContain("r2");
    refetch.mockClear();
    fetchRunDetail.mockResolvedValue({ status: "completed" });
    await screen.findByTestId("data-grid", {}, {timeout: 3500});
    expect(refetch).toHaveBeenCalledTimes(1);
  });
});

describe("DataGrid number display", () => {
  it("shows single-precision noise as its real precision and keeps the stored value on hover", async () => {
    api.fetchDatasetPage.mockResolvedValue({
      run_id: "r1", node_id: "stage:raw", artifact_id: "a", columns: ["educ", "region"], total_rows: 1,
      offset: 0, row_numbers: [1], rows: [{ educ: 84.80000305175781, region: 1 }],
    });
    renderView();
    const cell = await screen.findByText("84.8");
    expect(cell).toHaveAttribute("title", "84.80000305175781");
  });
});
