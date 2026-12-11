import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { OperationsPanel } from "./OperationsPanel";
import * as api from "./manualApi";

const target = { kind: "dataset_node", run_id: "source", node_id: "table", artifact_id: "input.csv" };
const intent = { design: "example", measure: "x", terms: ["y", "z"] };
const preview = {
  target: { run_id: target.run_id, node_ref: target.node_id, artifact_id: target.artifact_id },
  request_id: "external", preview_id: "reviewed", fingerprint: "signed", status: "awaiting_confirmation",
  confirmation_required: true, revision: 1, workflow_id: null, operation_record_id: null,
  expected_effect: ["Fit model"], risks: [], steps: [], error: null,
  research: { intent, assumptions: ["Independent observations"] },
};

vi.mock("../dataView/dataViewApi", () => ({
  listDatasets: async () => [{ node_id: "table", label: "Input" }],
  fetchDatasetPage: async () => ({ artifact_id: "input.csv", columns: ["x", "y", "z"] }),
}));

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

async function openResearch() {
  vi.spyOn(api, "catalog").mockResolvedValue({ catalog_version: "workbench.operations/v1", total: 0, operations: [] });
  vi.spyOn(api, "researchIntents").mockResolvedValue({ intents: [{
    id: "example", title: "Example design", schema: {
      type: "object", required: ["design", "measure", "terms"], additionalProperties: false,
      properties: {
        design: { const: "example" },
        measure: { title: "Measure", type: "string", "x-column": true },
        level: { title: "Level", anyOf: [{ type: "string" }, { type: "number" }] },
        terms: { title: "Terms", type: "array", minItems: 1, items: { type: "string" }, "x-column": true },
      },
    },
  }] });
  vi.spyOn(api, "execute").mockResolvedValue({
    ...preview, status: "completed", confirmation_required: false,
    research: { ...preview.research, results: [{ label: "Estimate", value: 12, refs: ["run:table"] }] },
  });
  render(<OperationsPanel projectRoot="/test" runId="source" models={[]} onClose={vi.fn()}
    onRefresh={vi.fn()} onOpenRun={vi.fn()} onDedicated={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "Research" }));
  await screen.findByRole("option", { name: "Example design" });
}

it("binds columns from declarations and drops the preview on any edit", async () => {
  vi.spyOn(api, "previewResearch").mockImplementation(async (_, body) => ({ ...preview, request_id: body.request_id }));
  await openResearch();
  fireEvent.change(screen.getByLabelText("Research design"), { target: { value: "example" } });
  fireEvent.change(screen.getByLabelText("Measure"), { target: { value: "x" } });
  fireEvent.change(screen.getByLabelText("Level"), { target: { value: "01" } });
  fireEvent.change(screen.getByLabelText("Level value type"), { target: { value: "1" } });
  expect(screen.getByLabelText("Level")).toHaveValue(null);
  for (const name of ["y", "z"]) fireEvent.click(screen.getByRole("button", { name }));
  fireEvent.click(screen.getByRole("button", { name: "Preview analysis" }));
  await screen.findByText("Independent observations");
  expect(api.previewResearch).toHaveBeenCalledWith("/test", { request_id: expect.any(String), target, intent });
  expect(screen.getByText("Confirm analysis")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "z" }));
  expect(screen.queryByText("Confirm analysis")).toBeNull();
  expect(api.execute).not.toHaveBeenCalled();
});

it("checks the MCP dataset, shows assumptions and uses only frozen tokens after explicit approval", async () => {
  vi.spyOn(api, "loadResearchPreview")
    .mockResolvedValueOnce({ ...preview, target: { ...preview.target, artifact_id: "other.csv" } })
    .mockResolvedValue(preview);
  await openResearch();
  fireEvent.click(screen.getByText("Review MCP preview"));
  fireEvent.change(screen.getByLabelText("MCP request ID"), { target: { value: "external" } });
  fireEvent.click(screen.getByText("Load preview"));
  expect(await screen.findByRole("alert")).toHaveTextContent("different dataset");
  expect(screen.queryByText("Confirm analysis")).toBeNull();
  fireEvent.click(screen.getByText("Load preview"));
  expect(await screen.findByText("Independent observations")).toBeVisible();
  expect(screen.getByText("Measure")).toBeVisible();
  expect(api.loadResearchPreview).toHaveBeenCalledWith("/test", "external");
  expect(api.execute).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Confirm analysis"));
  expect(await screen.findByText("Estimate")).toBeVisible();
  fireEvent.click(screen.getByText("Evidence"));
  expect(screen.getByText("run:table")).toBeVisible();
  expect(api.execute).toHaveBeenCalledWith("/test", {
    mode: "confirm", request_id: "external", preview_id: "reviewed", fingerprint: "signed",
  });
});
