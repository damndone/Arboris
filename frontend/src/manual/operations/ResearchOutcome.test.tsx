import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { Outcome } from "../manualApi";
import { OutcomeView } from "./OutcomeView";

afterEach(cleanup);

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
