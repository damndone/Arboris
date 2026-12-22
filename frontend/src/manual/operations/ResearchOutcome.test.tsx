import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { Outcome } from "../manualApi";
import { OutcomeView } from "./OutcomeView";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("keeps the cited evidence visible, folds other outputs and preserves distinct risks", () => {
  const outcome: Outcome = {
    request_id: "study", preview_id: "preview", fingerprint: "receipt", revision: 1, status: "completed",
    confirmation_required: false, workflow_id: null, operation_record_id: null, target: {}, error: null,
    expected_effect: [], risks: ["Conditions", "Creates files"],
    research: { intent: {}, assumptions: ["Conditions"], results: [{ label: "Estimate", value: 2, refs: ["run:estimate"] }] },
    steps: [{
      step_id: "fit", operation_id: "example", status: "completed", spec: {}, error: null,
      row_counts: {}, node_refs: [],
      artifact_refs: ["data", "estimate", "log"].map((artifact_id) => ({ run_id: "run", artifact_id })),
    }],
  };
  render(<OutcomeView projectRoot="/test" operations={[]} outcome={outcome} busy={false} onConfirm={vi.fn()} onOpenRun={vi.fn()} />);
  expect(screen.getByText("View estimate")).toBeVisible();
  expect(screen.getByText("View data")).not.toBeVisible();
  expect(screen.getByLabelText("Check before running")).toHaveTextContent("Creates files");
  expect(screen.queryByText("Conditions")).toBeNull();
  fireEvent.click(screen.getByText("More results (2)"));
  expect(screen.getByText("View data")).toBeVisible();
  expect(screen.getByText("View log")).toBeVisible();
});

it("opens the fitted node, keeps the last selection and renders only sandboxed report HTML", async () => {
  const outcome: Outcome = {
    request_id: "study", preview_id: "preview", fingerprint: "receipt", revision: 1, status: "completed",
    confirmation_required: false, workflow_id: null, operation_record_id: null, target: {}, error: null,
    expected_effect: [], risks: [], research: { intent: {}, assumptions: [], results: [] },
    steps: [{
      step_id: "fit", operation_id: "example", display_name: "Fitted model", status: "completed", spec: {}, error: null,
      row_counts: {}, node_refs: [{run_id: "r", node_id: "stage"}, {run_id: "r", node_id: "fitted", model: true}],
      artifact_refs: [],
    }, {
      step_id: "report", operation_id: "report.compose", status: "completed", spec: {}, error: null,
      row_counts: {}, node_refs: [], artifact_refs: [
        { run_id: "r", artifact_id: "collection" }, { run_id: "r", artifact_id: "web", report_format: "html" },
        { run_id: "r", artifact_id: "paper", report_format: "pdf" }, { run_id: "r", artifact_id: "table", report_format: "xlsx" },
      ],
    }],
  };
  const open = vi.fn();
  let finish!: (value: Response) => void;
  const stale = new Promise<Response>((resolve) => { finish = resolve; });
  const fetch = vi.fn().mockReturnValueOnce(stale)
    .mockResolvedValueOnce(new Response("<p>Estimate</p>", {headers: {"Content-Type": "text/html; charset=UTF-8"}}))
    .mockResolvedValueOnce(Response.json({unexpected: true}));
  vi.stubGlobal("fetch", fetch);
  render(<OutcomeView projectRoot="/test" operations={[]} outcome={outcome} busy={false} onConfirm={vi.fn()} onOpenRun={open} />);
  expect(screen.getByText("Fitted model")).toBeVisible();
  expect(screen.getByText("Open stage")).not.toBeVisible();
  fireEvent.click(screen.getByText("Open model"));
  expect(open).toHaveBeenCalledWith("r", "fitted");
  for (const label of ["HTML", "PDF", "Excel"]) expect(screen.getByRole("link", {name: "Download " + label})).toBeVisible();
  const view = screen.getByText("View report");
  fireEvent.click(view);
  fireEvent.click(view);
  fireEvent.click(view);
  const frame = await screen.findByTitle("Analysis report");
  expect(frame).toHaveAttribute("sandbox", "");
  expect(frame.getAttribute("srcdoc")).toMatch(/^<!doctype html><meta http-equiv=/);
  expect(frame.getAttribute("srcdoc")).toContain("default-src 'none'");
  expect(frame.getAttribute("srcdoc")).toContain("<p>Estimate</p>");
  expect(fetch.mock.calls[1][0]).toContain("view=local");
  await act(async () => { finish(Response.json({unexpected: true})); });
  expect(frame).toBeVisible();
  fireEvent.click(view);
  fireEvent.click(view);
  expect(await screen.findByRole("alert")).toHaveTextContent("not HTML");
  expect(screen.queryByTitle("Analysis report")).toBeNull();
});
