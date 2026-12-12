import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { OperationsPanel } from "./OperationsPanel";
import { GoalFields, type Goal } from "./ResearchGoals";
import * as api from "./manualApi";

const target = { kind: "dataset_node", run_id: "source", node_id: "table", artifact_id: "input.csv" };
const intent = { design: "example", measure: "x", terms: ["y", "z"] };
it("preserves numbered model roles when removing an earlier unrelated goal", () => {
  const goals: Goal[] = ["x", "y", "z", "compare"].map((id) => ({
    key: id, inputs: [], bindings: {},
    method: { id, title: id, route: "workflow", schema: { type: "object" } },
  }));
  goals[3].method.requirements = { model_roles: ["full", "restricted"] };
  goals[3].bindings = { full: 2, restricted: 3, level: 95 };
  const edit = vi.fn();
  render(<GoalFields goals={goals} columns={[]} onChange={edit} />);
  expect(screen.getByLabelText("Remove goal 2")).toBeDisabled();
  expect(screen.getByLabelText("Remove goal 3")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("Remove goal 1"));
  expect(edit.mock.calls[0][0][2].bindings).toEqual({ full: 1, restricted: 2, level: 95 });
});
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

it("loads only a selected method's fields and submits bound goals with explicit inputs before confirmation", async () => {
  const model = { id: "model.ols", title: "Linear fit", route: "model" };
  const check = { id: "postestimation.margins", title: "Margins", route: "workflow" };
  const fields = {
    outcome: { type: "string" },
    predictors: { type: "array", items: { type: "string" }, minItems: 1 },
  };
  const reads = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const id = new URL(String(url), location.href).searchParams.get("capability");
    const schema = { type: "object", additionalProperties: false,
      ...(id === model.id ? { properties: fields, required: Object.keys(fields) } : {}) };
    const items = id ? [{ ...(id === model.id ? model : check), schema }] : [model, check];
    return Response.json({ items, total: items.length });
  });
  vi.spyOn(api, "previewResearch").mockImplementation(async (_, body) => ({
    ...preview, request_id: body.request_id, research: { intent: body.intent, assumptions: ["Checks deferred"] },
  }));
  await openResearch();
  expect(reads).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Research design"), { target: { value: "compose" } });
  fireEvent.click(await screen.findByRole("button", { name: "Linear fit" }));
  fireEvent.change(await screen.findByLabelText("Goal 1.outcome"), { target: { value: "y" } });
  expect(reads.mock.calls.map(([url]) => new URL(String(url), location.href).searchParams.get("capability")))
    .toEqual([null, model.id]);
  fireEvent.click(screen.getByText("Preview analysis"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Goal 1.predictors");
  expect(api.previewResearch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "x" }));
  fireEvent.click(screen.getByText("Add goal"));
  fireEvent.click(await screen.findByRole("button", { name: "Margins" }));
  fireEvent.click(await screen.findByText("Use earlier goals"));
  fireEvent.click(screen.getByRole("checkbox", { name: /Linear fit/ }));
  expect(screen.getByRole("button", { name: "Remove goal 1" })).toBeDisabled();
  fireEvent.click(screen.getByText("Preview analysis"));
  expect(await screen.findByText("Checks deferred")).toBeVisible();
  expect(api.previewResearch).toHaveBeenCalledWith("/test", {
    request_id: expect.any(String), target, intent: { design: "compose", goals: [
      { capability: model.id, bindings: { outcome: "y", predictors: ["x"] } },
      { capability: check.id, bindings: {}, from: [1] },
    ] },
  });
  expect(screen.getByText("Confirm analysis")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Remove goal 2" }));
  expect(screen.queryByText("Confirm analysis")).toBeNull();
  expect(api.execute).not.toHaveBeenCalled();
});

it("pages through methods, shows restricted routes and refuses a mismatched detail", async () => {
  const item = { id: "model.ols", route: "model", title: "Linear fit" };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const params = new URL(String(url), location.href).searchParams;
    if (params.has("capability")) return Response.json({ items: [{ ...item, id: "other", schema: {} }], total: 1 });
    if (params.get("query") === "no matches" && params.get("offset") === "0") return Response.json({ items: [], total: 0 });
    if (params.get("offset") === "20") return Response.json({ items: [item], total: 21 });
    const items = Array.from({ length: 20 }, (_, i) => ({
      id: "restricted." + i, title: "Export " + i, route: "dedicated", reason: "Open Export " + i,
    }));
    return Response.json({ items, total: 21 });
  });
  await openResearch();
  fireEvent.change(screen.getByLabelText("Research design"), { target: { value: "compose" } });
  expect(await screen.findByText("Open Export 0")).toBeVisible();
  expect(screen.getByRole("button", { name: "Export 0" })).toBeDisabled();
  fireEvent.click(screen.getByText("Next"));
  fireEvent.click(await screen.findByRole("button", { name: "Linear fit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("unavailable");
  fireEvent.change(screen.getByLabelText("Search methods"), { target: { value: "no matches" } });
  expect(await screen.findByText("No matching methods.")).toBeVisible();
  expect(screen.queryByText("Preview analysis")).toBeNull();
  expect(api.execute).not.toHaveBeenCalled();
});

it("keeps an incomplete MCP goal receipt away from confirmation", async () => {
  vi.spyOn(api, "loadResearchPreview").mockResolvedValue({
    ...preview, research: { intent: { design: "compose", goals: [{ capability: "model.ols" }] }, assumptions: [] },
  });
  await openResearch();
  fireEvent.click(screen.getByText("Review MCP preview"));
  fireEvent.change(screen.getByLabelText("MCP request ID"), { target: { value: "external" } });
  fireEvent.click(screen.getByText("Load preview"));
  expect(await screen.findByRole("alert")).toHaveTextContent("research goals");
  expect(screen.queryByText("Confirm analysis")).toBeNull();
  expect(api.execute).not.toHaveBeenCalled();
});
