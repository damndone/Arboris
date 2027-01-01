import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { Operation, Outcome } from "../manualApi";
import { OutcomeView } from "./OutcomeView";
import { AgentOperationResult } from "../../workbench/agent/AgentOperationResult";
import { toOperationStatus } from "../../workbench/agent/agentSurfaceHelpers";
import type { AgentOperationRecord } from "../../workbench/agent/agentTypes";
import { PostEstimationResultTable } from "../../workbench/views/TableViewTables";
import type { PostEstimationResult } from "../../api";

afterEach(cleanup);

const REASON = "causal_direction needs continuous variables. binary (two distinct values): training.";
const refused = {
  state: "not_applicable" as const, reason: REASON,
  alternatives: [{ operation_id: "test.t_tests", title: "t-test (two groups)" }, { operation_id: "test.gone", title: "Retired test" }],
};
const ttest = { id: "test.t_tests", name: "t-test", execution: { kind: "workflow" } } as unknown as Operation;

const step = (step_id: string, status: string, calculation?: Outcome["steps"][number]["calculation"], error: string | null = null) => ({
  step_id, operation_id: "test.causal_direction", display_name: `Step ${step_id}`, status, calculation, error, spec: {},
  row_counts: {}, node_refs: [], artifact_refs: status === "completed" ? [{ run_id: "run", artifact_id: step_id }] : [],
});

function show(status: string, state: NonNullable<Outcome["calculation"]>["state"] | undefined, steps: Outcome["steps"],
  { outcomeError = null, ...extra }: { outcomeError?: Outcome["error"]; [prop: string]: unknown } = {}) {
  const outcome: Outcome = {
    request_id: "r", preview_id: "p", fingerprint: "f", revision: 1, status, confirmation_required: false,
    workflow_id: null, operation_record_id: null, target: {}, error: outcomeError, expected_effect: [], risks: [], steps,
    ...(state ? { calculation: { state } } : {}),
  };
  const { container } = render(<OutcomeView projectRoot="/test" operations={[ttest]} outcome={outcome} busy={false}
    onConfirm={vi.fn()} onOpenRun={vi.fn()} {...extra} />);
  return [...container.querySelectorAll("li[data-status] .op-chip")].map((chip) => chip.textContent);
}

it("shows a refusal as one, keeps its saved record and offers the methods that apply", () => {
  const onUseMethod = vi.fn();
  expect(show("completed", "not_applicable", [step("pair", "completed", refused)], { onUseMethod })).toEqual(["Method not applicable"]);
  expect(screen.getByRole("heading", { level: 3 })).toHaveTextContent("Method not applicable");
  expect(screen.queryByText("Completed")).toBeNull();
  expect(screen.getByRole("note")).toHaveTextContent(REASON);
  expect(screen.getByRole("button", { name: "View saved result" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "t-test (two groups)" }));
  expect(onUseMethod).toHaveBeenCalledWith("pair", "test.t_tests");
  expect(screen.queryByRole("button", { name: "Retired test" })).toBeNull();
  expect(screen.getByText("Retired test")).toBeVisible();
});

it("keeps computed steps beside a refused one", () => {
  expect(show("completed", "partial", [step("a", "completed", { state: "computed" }), step("b", "completed", refused)]))
    .toEqual(["Completed", "Method not applicable"]);
  expect(screen.getByRole("heading", { level: 3 })).toHaveTextContent("Partly computed");
});

it("says a stopped step's own reason once, with the methods that fit", () => {
  const wrapped = "workflow capability failed closed: " + REASON;
  show("failed", "not_applicable", [step("a", "failed", refused, wrapped)],
    { onRetry: vi.fn(), outcomeError: { message: "workflow did not complete; failed steps: a: " + wrapped } });
  expect(screen.getByRole("note")).toHaveTextContent(REASON);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  cleanup();
  show("failed", "failed", [step("a", "failed", { state: "failed", reason: "worker stopped" }, "worker stopped")],
    { outcomeError: { message: "workflow did not complete; failed steps: a: worker stopped" } });
  expect(screen.getAllByRole("alert").map((alert) => alert.textContent)).toEqual(["worker stopped"]);
  cleanup();
  show("failed", undefined, [step("a", "pending")], { outcomeError: { message: "The project is read only." } });
  expect(screen.getByRole("alert")).toHaveTextContent("The project is read only.");
});

it("separates a failure that can be retried from what it blocked", () => {
  const onRetry = vi.fn();
  expect(show("failed", "failed", [
    step("a", "failed", { state: "failed", reason: "worker stopped" }, "worker stopped"),
    step("b", "blocked", { state: "blocked", reason: "dependency failed or was blocked" }, "dependency failed or was blocked"),
  ], { onRetry })).toEqual(["Failed", "Blocked"]);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(onRetry).toHaveBeenCalledOnce();
});

it("does not offer to repeat a refusal, and leaves a preview and a run in progress as they were", () => {
  show("failed", "refused", [step("a", "failed", { state: "refused", reason: "not identified" }, "not identified")], { onRetry: vi.fn() });
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  cleanup();
  expect(show("awaiting_confirmation", undefined, [step("a", "pending", { state: "pending" })])).toEqual(["Pending"]);
  expect(screen.getByRole("heading", { level: 3 })).toHaveTextContent("Ready to run");
  cleanup();
  expect(show("running", undefined, [step("a", "running", { state: "pending" })])).toEqual(["Running"]);
  cleanup();
  expect(show("completed", undefined, [step("a", "completed")])).toEqual(["Completed"]);
});

const entry = {
  artifact_id: "saved", artifact_type: "workflow_capability_result", operation_id: "test.causal_direction", title: "Causal direction of a pair",
  run_id: "run", model_run_id: "", workflow_id: "w", workflow_step_id: "pair", calculation: refused,
  result: { results: [{ status: "refused", reason: REASON }] },
} as unknown as PostEstimationResult;

it("names the refusal in Tables and opens it in the Agent's result", () => {
  render(<PostEstimationResultTable entry={entry} />);
  expect(screen.getByRole("note")).toHaveTextContent(REASON);
  cleanup();
  const record = {
    record_id: "op", operation_id: "operation.multi_step", status: "completed", outputs: { post_estimation_results: [entry] },
    verification: { passed: true }, calculation: { state: "not_applicable", steps: { pair: refused } },
  } as unknown as AgentOperationRecord;
  const { container } = render(<AgentOperationResult operation={toOperationStatus(record)} />);
  expect(container.querySelector("details")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("Analysis · Method not applicable");
  expect(screen.getByRole("note")).toHaveTextContent(/Use instead:\s*t-test \(two groups\)/);
  cleanup();
  render(<AgentOperationResult operation={toOperationStatus({ ...record, calculation: undefined })} />);
  expect(screen.getByText("Results of 1 step")).toBeVisible();
});
