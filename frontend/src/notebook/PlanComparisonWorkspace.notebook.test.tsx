import {
  clickButton, clickByTestId, expectButton, expectContent,
  expectNoTestId, expectText, expectVisibleText, getByTestId,
} from "../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PlanComparisonWorkspace } from "./PlanComparisonWorkspace";
import { rootToSlug } from "../workbench/projectSlug";
import type { NotebookReadyView } from "./contracts";
import { parseNotebookExecutionResult } from "./contracts";
import {
  canonicalEtsResult,
  canonicalOptionExecution,
  canonicalOptionRevision,
  draftReceiptFixture,
} from "./fixtures/canonicalMocks";
import { provisionalContextSlice } from "./fixtures/provisionalContextSlice";

function ready(overrides: Partial<NotebookReadyView["notebook"]> = {}): NotebookReadyView {
  return {
    status: "ready",
    notebook: {
      notebook_id: "nb_0001",
      run_family_id: "run-family:11111111-1111-4111-8111-111111111111",
      narrative: [
        {
          entry_id: "nar_1",
          kind: "user",
          text: "Is the ARMA residual structure at lag 12 seasonality?",
          occurred_at: "2026-07-22T16:19:00+00:00",
        },
        {
          entry_id: "nar_2",
          kind: "agent",
          text: "The residual ACF still shows structure at lag 12.",
          occurred_at: "2026-07-22T16:20:00+00:00",
        },
      ],
      options: [canonicalOptionRevision()],
      contextSlice: provisionalContextSlice(),
      confirmation: null,
      execution: null,
      result: null,
      selection: null,
      ...overrides,
    },
  };
}

describe("PlanComparisonWorkspace — six states, none of them lying", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows a completed capability's durable refs without claiming an unprojected output contract check", () => {
    const result = parseNotebookExecutionResult({ option_id: "opt_custom", option_revision: 1,
      run_id: "run_custom", execution_status: "succeeded", committed: true,
      capability_execution: { dispatch_status: "completed", attempt_id: "attempt.custom", receipt_ref: "receipt.custom",
        completion_ref: "a".repeat(64), artifact_validation_ref: "b".repeat(64), object_graph_ref: "c".repeat(64),
        assessment_ref: "d".repeat(64), output_bundle_ref: "e".repeat(64), attestation_ref: "f".repeat(64) } });
    render(<PlanComparisonWorkspace view={ready({ executionResults: { opt_custom: result } })} />);
    expect(getByTestId("notebook-surface")).toHaveAttribute("data-state", "success");
    const summary = getByTestId("notebook-execution-summary");
    expect(summary).toHaveTextContent("capability dispatch completed");
    expect(summary).toHaveTextContent("receipt.custom");
    expect(summary).not.toHaveTextContent("output contract passed");
  });

  it("puts the current comparison first and retains earlier choices as collapsed history", () => {
    const old = canonicalOptionRevision();
    const current = { ...old, option_id: "current", batch_id: "batch_new", created_at: "2026-10-21T01:00:00Z" };
    render(<PlanComparisonWorkspace view={ready({ options: [old, current], currentBatchId: "batch_new" })} />);
    expect(screen.getByRole("heading", { name: "Compare analysis plans" })).toBeInTheDocument();
    const batches = screen.getAllByTestId(/^notebook-option-batch-/);
    expect(batches[0]).toHaveAttribute("open");
    expect(batches[0]).toHaveTextContent("batch_new");
    expect(batches[1]).not.toHaveAttribute("open");
    expect(screen.getByText("Analysis record").closest("details")).not.toHaveAttribute("open");
  });

  it("loading: says the context is being compiled and shows no options", () => {
    render(<PlanComparisonWorkspace view={{ status: "loading" }} />);
    expectContent("notebook-loading", "Compiling the bounded notebook context…");
    expectNoTestId("notebook-option-list");
  });

  it("makes the user-selected Plan or Action mode explicit", () => {
    const onInteractionModeChange = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={ready()}
        onInteractionModeChange={onInteractionModeChange}
      />,
    );

    expect(getByTestId("notebook-mode-plan")).toHaveAttribute("aria-pressed", "true");
    expect(getByTestId("notebook-mode-action")).toHaveAttribute("aria-pressed", "false");
    clickByTestId("notebook-mode-action");
    expect(onInteractionModeChange).toHaveBeenCalledWith("action");
    expect(screen.getByRole("table", { name: "Analysis plan comparison" })).toBeInTheDocument();
    expectText("Compiled source context");
  });

  it("uses one-Draft, non-executing language in Action mode", () => {
    render(<PlanComparisonWorkspace view={ready()} interactionMode="action" />);

    expect(getByTestId("notebook-mode-action")).toHaveAttribute("aria-pressed", "true");
    expectText("What should Workbench do?");
    expectButton("Check and prepare Draft");
    expectText(/Nothing runs until you confirm/);
    expect(screen.queryByRole("table", { name: "Analysis plan comparison" })).toBeNull();
  });

  it("loading (planning phase): names the slow agent step so it does not read as a hang", () => {
    vi.useFakeTimers();
    const onCancelPlanning = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={{ status: "loading", phase: "planning" }}
        onCancelPlanning={onCancelPlanning}
      />,
    );
    expectContent("notebook-loading", "Planning analysis options with the agent…");
    expectContent("notebook-planning-progress", "Validating evidence-bound options");
    expectContent("notebook-planning-progress", "How the plan is being formed");
    act(() => vi.advanceTimersByTime(5_000));
    expectContent("notebook-planning-elapsed", "Elapsed 5s");
    clickByTestId("notebook-cancel-planning");
    expect(onCancelPlanning).toHaveBeenCalledOnce();
    vi.useRealTimers();
  });

  it("planning: shows the server budget so a slow pass is not read as a hang", () => {
    vi.useFakeTimers();
    render(
      <PlanComparisonWorkspace
        view={{ status: "loading", phase: "planning" }}
        planningDeadlineSeconds={180}
      />,
    );

    act(() => vi.advanceTimersByTime(68_000));
    // The number that was missing at 68s: the reader could not tell a request
    // still inside its budget from one that had hung.
    expectContent("notebook-planning-elapsed", "Elapsed 68s / 180s");
    expect(getByTestId("notebook-planning-progress")).not.toHaveAttribute(
      "data-overdue",
      "true",
    );
    vi.useRealTimers();
  });

  it("planning: marks the pass overdue once the published budget is exceeded", () => {
    vi.useFakeTimers();
    render(
      <PlanComparisonWorkspace
        view={{ status: "loading", phase: "planning" }}
        planningDeadlineSeconds={180}
      />,
    );

    act(() => vi.advanceTimersByTime(181_000));
    expect(getByTestId("notebook-planning-progress")).toHaveAttribute(
      "data-overdue",
      "true",
    );
    expectContent("notebook-planning-elapsed", "the server is ending it");
    vi.useRealTimers();
  });

  it("planning: keeps counting the same attempt across a remount", () => {
    vi.useFakeTimers();
    const startedAtMs = Date.now();
    const { unmount } = render(
      <PlanComparisonWorkspace
        view={{ status: "loading", phase: "planning" }}
        planningDeadlineSeconds={180}
        planningStartedAtMs={startedAtMs}
      />,
    );

    act(() => vi.advanceTimersByTime(150_000));
    expectContent("notebook-planning-elapsed", "Elapsed 150s / 180s");

    // The request outlives this component; the counter must too. Anchored to
    // mount time it restarted at 0s here, reporting a nearly spent budget as
    // barely touched.
    unmount();
    render(
      <PlanComparisonWorkspace
        view={{ status: "loading", phase: "planning" }}
        planningDeadlineSeconds={180}
        planningStartedAtMs={startedAtMs}
      />,
    );

    expectContent("notebook-planning-elapsed", "Elapsed 150s / 180s");
    act(() => vi.advanceTimersByTime(31_000));
    expect(getByTestId("notebook-planning-progress")).toHaveAttribute(
      "data-overdue",
      "true",
    );
    vi.useRealTimers();
  });

  it("planning: falls back to a plain elapsed counter without a published budget", () => {
    vi.useFakeTimers();
    render(<PlanComparisonWorkspace view={{ status: "loading", phase: "planning" }} />);

    act(() => vi.advanceTimersByTime(5_000));
    expectContent("notebook-planning-elapsed", "Elapsed 5s");
    expect(getByTestId("notebook-planning-elapsed")).not.toHaveTextContent("/");
    vi.useRealTimers();
  });

  it("error: shows the error code and message, and no success wording", () => {
    render(
      <PlanComparisonWorkspace
        view={{
          status: "error",
          error: {
            code: "TOOL_OUTPUT_BUDGET_EXCEEDED",
            message: "artifacts_index projection exceeded the 8192-character tool budget",
          },
        }}
      />,
    );
    const error = getByTestId("notebook-error");
    expect(error).toHaveTextContent("TOOL_OUTPUT_BUDGET_EXCEEDED");
    expect(error).toHaveTextContent(
      "artifacts_index projection exceeded the 8192-character tool budget",
    );
    expectNoTestId("notebook-success");
  });

  it("materialization failure exposes an explicit recovery action without success state", () => {
    const onReplan = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={{
          status: "error",
          error: {
            code: "OPTION_MATERIALIZATION_FAILED",
            message: "genesis materialization rejected an incomplete model",
          },
        }}
        onReplan={onReplan}
      />,
    );

    expectContent("notebook-replan-options", "Replan with current evidence");
    clickByTestId("notebook-replan-options");
    expect(onReplan).toHaveBeenCalledOnce();
    expectNoTestId("notebook-success");
  });

  it("planning timeout remains explicitly retryable", () => {
    const onReplan = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={{
          status: "error",
          error: {
            code: "NOTEBOOK_PLANNING_TIMEOUT",
            message: "Notebook planning provider exceeded 60s",
          },
        }}
        onReplan={onReplan}
      />,
    );

    clickByTestId("notebook-replan-options");
    expect(onReplan).toHaveBeenCalledOnce();
  });

  it("planning provider failure offers both retry and a safe exit", () => {
    const onReplan = vi.fn();
    const onExitPlanning = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={{
          status: "error",
          error: {
            code: "NOTEBOOK_PLANNING_UNAVAILABLE",
            message: "LLMUpstreamError",
          },
        }}
        onReplan={onReplan}
        onExitPlanning={onExitPlanning}
      />,
    );

    clickButton("Retry planning");
    clickButton("Exit planning");

    expect(onReplan).toHaveBeenCalledOnce();
    expect(onExitPlanning).toHaveBeenCalledOnce();
  });

  it("planning provider failure over a preserved Notebook offers retry and exit", () => {
    const onReplan = vi.fn();
    const onExitPlanning = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={ready()}
        planningError={{
          code: "NOTEBOOK_PLANNING_UNAVAILABLE",
          message: "LLMUpstreamError",
        }}
        onReplan={onReplan}
        onExitPlanning={onExitPlanning}
      />,
    );

    clickButton("Retry planning");
    clickButton("Exit planning");

    expect(onReplan).toHaveBeenCalledOnce();
    expect(onExitPlanning).toHaveBeenCalledOnce();
  });

  it("empty: says no options were proposed rather than rendering an empty list", () => {
    render(<PlanComparisonWorkspace view={ready({ options: [] })} />);
    expectContent("notebook-empty", "No analysis options for this context yet");
  });

  it("pending: an executing option shows as running, never as a result", () => {
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [{ ...canonicalOptionRevision(), lifecycle_status: "executing" }],
          execution: { ...canonicalOptionExecution(), run_id: "run-9ab" },
        })}
      />,
    );
    expectContent("notebook-pending", "Executing opt_7f3a1c rev 2 as run-9ab — no result yet");
    expectNoTestId("notebook-success");
  });

  it("confirmation: shows the plan diff and required artifacts before anything runs", () => {
    const selected = {
      ...canonicalOptionRevision(),
      lifecycle_status: "selected" as const,
      materializable: true,
    };
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [selected],
          confirmation: {
            option: selected,
            execution: canonicalOptionExecution(),
            plan_diff: [
              { field: "model_type", from: "time_series.arma_garch", to: "time_series.ets" },
              { field: "damped_trend", from: null, to: "true" },
            ],
          },
        })}
      />,
    );

    const confirmation = getByTestId("notebook-confirmation");
    expect(confirmation).toHaveTextContent(
      "model_type: time_series.arma_garch → time_series.ets",
    );
    expect(confirmation).toHaveTextContent("damped_trend: (unset) → true");
    expect(confirmation).toHaveTextContent("ets_1 · model_result · required");
    expectContent("confirmation-pins", "opt_7f3a1c rev 2 · prop_51de90 rev 1");
    expectContent("confirmation-confirm", "Confirm");
    expectNoTestId("notebook-success");
    const card = getByTestId(`option-card-${selected.option_id}`);
    expect(card.nextElementSibling).toBe(getByTestId("notebook-confirmation-slot"));
    expect(getByTestId("notebook-confirmation-slot")).toHaveFocus();
  });

  it("success: renders the executed result exactly as the ETS packet states it", () => {
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [{ ...canonicalOptionRevision(), lifecycle_status: "executed" }],
          execution: { ...canonicalOptionExecution(), run_id: "run-9ab" },
          result: canonicalEtsResult(),
        })}
      />,
    );

    const success = getByTestId("notebook-success");
    expect(success).toHaveTextContent("ETS(A,Ad,N)");
    expect(success).toHaveTextContent("VIXCLS");
    expect(success).toHaveTextContent("n_obs 2610");
    expect(success).toHaveTextContent("excluded 0 ()");
    expect(success).toHaveTextContent("AIC 12043.72");
    expect(success).toHaveTextContent("BIC 12078.9226330019");
    expect(success).toHaveTextContent("converged");
    expect(success).toHaveTextContent("run-9ab");
  });

  it.each([1, 2])("opens each saved result in a %i-branch workflow without assuming an active head", (count) => {
    render(
      <PlanComparisonWorkspace
        projectRoot="/project"
        view={ready({
          executionResults: {
            opt_workflow: {
              option_id: "opt_workflow",
              option_revision: 1,
              run_id: null,
              execution_status: "succeeded",
              committed: true,
              artifact_validation: {
                contract_profile: "artifact-identity-type-count/v1",
                validation_status: "passed",
                checked_dimensions: ["artifact_id"],
                not_evaluated_dimensions: ["payload_schema"],
                issues: [],
              },
              workflow_execution: {
                workflow_id: "workflow_1",
                plan_fingerprint: "plan_1",
                status: "completed",
                branch_runs: [
                  { branch_id: "baseline", run_id: "run_1", artifact_ids: ["model_result"] },
                  { branch_id: "extended", run_id: "run_2", artifact_ids: ["model_result"] },
                ].slice(0, count),
                post_estimation_artifact_ids: count === 2 ? ["joint_f"] : [],
              },
            },
          },
        })}
      />,
    );

    const summary = getByTestId("notebook-execution-summary");
    expect(summary).not.toHaveTextContent("run unassigned");
    expect(summary).not.toHaveTextContent("0 analysis artifacts");
    if (count === 2) {
      expect(summary).toHaveTextContent("2 model branches");
      expect(summary).toHaveTextContent("no single active head");
      expect(summary).toHaveTextContent("1 analysis artifact");
    } else {
      expectVisibleText(/1 model branch$/);
    }
    const links = screen.getAllByRole("link", {name: /Open saved result/});
    expect(links).toHaveLength(count);
    links.forEach((link, i) => expect(link).toHaveAttribute("href",
      `/runs/run_${i + 1}?project_root=%2Fproject&tab=overview`));
  });

  it("shows a failed workflow root cause exactly once without raw exception prose", () => {
    render(
      <PlanComparisonWorkspace
        projectRoot="/project"
        view={ready({
          executionResults: {
            opt_hurdle_failure: {
              option_id: "opt_hurdle_failure",
              option_revision: 1,
              run_id: null,
              execution_status: "failed",
              committed: false,
              artifact_validation: {
                contract_profile: "artifact-identity-type-count/v1",
                validation_status: "failed",
                checked_dimensions: ["artifact_id"],
                not_evaluated_dimensions: ["payload_schema"],
                issues: [
                  {
                    code: "ARTIFACT_REQUIRED_MISSING",
                    severity: "blocking",
                    artifact_id: "notebook_workflow_result_1",
                    detail: "required artifact was not registered",
                    observed_count: 0,
                  },
                ],
              },
              workflow_execution: {
                workflow_id: "workflow_hurdle_failure",
                plan_fingerprint: "plan_failure",
                status: "failed",
                branch_runs: [{ branch_id: "partial", run_id: "run_1", artifact_ids: ["model_result"] }],
                post_estimation_artifact_ids: [],
                failed_steps: [
                  {
                    step_id: "hurdle_nb",
                    operation_id: "glm.hurdle_negative_binomial",
                    status: "failed",
                    error_code: "GLM_NONCONVERGENCE",
                  },
                ],
              },
            },
          },
        })}
      />,
    );

    const summary = getByTestId("notebook-execution-summary");
    expect(summary).toHaveTextContent(
      "glm.hurdle_negative_binomial · GLM_NONCONVERGENCE",
    );
    expect(summary.textContent?.match(/GLM_NONCONVERGENCE/g)).toHaveLength(1);
    expect(summary).not.toHaveTextContent("zero gate optimizer");
    expect(screen.queryByRole("link", {name: /Open saved result/})).toBeNull();
  });

  it("renders a bounded model-neutral execution summary for non-ETS results", () => {
    const option = { ...canonicalOptionRevision(), lifecycle_status: "executed" as const };
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [option],
          executionResults: {
            [option.option_id]: {
              option_id: option.option_id,
              option_revision: option.option_revision,
              run_id: "run-arma-1",
              execution_status: "succeeded",
              committed: true,
              artifact_validation: {
                contract_profile: "artifact-identity-type-count/v1",
                validation_status: "passed",
                checked_dimensions: ["artifact_id", "artifact_type", "count", "step"],
                not_evaluated_dimensions: ["payload_schema"],
                issues: Array.from({ length: 10 }, (_, index) => ({
                  code: "ARTIFACT_UNDECLARED",
                  severity: "informational",
                  artifact_id: `extra_${index}`,
                  detail: "not named by the contract",
                  observed_count: 1,
                })),
              },
            },
          },
        })}
      />,
    );

    const summary = getByTestId("notebook-execution-summary");
    expect(summary).toHaveTextContent("run-arma-1");
    expect(summary).toHaveTextContent("output contract passed");
    expect(summary).toHaveTextContent("2 additional artifact notes omitted");
    expect(summary).not.toHaveTextContent("extra_9");
  });
  it("a run that finished but missed a required artifact is not shown as a result", () => {
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [{ ...canonicalOptionRevision(), lifecycle_status: "selected" }],
          execution: { ...canonicalOptionExecution(), run_id: "run-9ab" },
          result: canonicalEtsResult(),
          outcome: {
            execution_status: "succeeded",
            validation_status: "failed",
            validation_profile: "artifact-identity-type-count/v1",
            checked_dimensions: ["artifact_id", "artifact_type", "count", "step"],
            not_evaluated_dimensions: ["payload_schema"],
            observed: [
              {
                artifact_id: "ets_1",
                observed_count: 0,
                satisfied: false,
                issue_code: "ARTIFACT_MISSING",
              },
            ],
          },
        })}
      />,
    );

    expectNoTestId("notebook-success");
    expectContent("notebook-contract-failure", "execution succeeded · output contract failed — this is not a result");
    expectContent("notebook-contract-failure", "ets_1 · observed 0 · ARTIFACT_MISSING");
  });
});

describe("PlanComparisonWorkspace — persisted option batches and the visible slice", () => {
  it("shows every persisted option while grouping options by generation batch", () => {
    const base = canonicalOptionRevision();
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [
            { ...base, option_id: "opt_a", rank: 1, batch_id: "batch_a" },
            { ...base, option_id: "opt_b", rank: 2, batch_id: "batch_a" },
            { ...base, option_id: "opt_c", rank: 1, batch_id: "batch_b" },
            { ...base, option_id: "opt_d", rank: 2, batch_id: "batch_b" },
          ],
        })}
      />,
    );
    expect(screen.getAllByTestId(/^option-card-/)).toHaveLength(4);
    expect(screen.getAllByTestId(/^notebook-option-batch-/)).toHaveLength(2);
    expectNoTestId("notebook-option-overflow");
  });

  it("collapses an older stale-only batch while keeping the latest actionable batch open", () => {
    const base = canonicalOptionRevision();
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [
            {
              ...base,
              option_id: "opt_old",
              batch_id: "batch_old",
              freshness_status: "stale",
            },
            {
              ...base,
              option_id: "opt_current",
              batch_id: "batch_current",
              freshness_status: "fresh",
            },
          ],
          currentBatchId: "batch_current",
        })}
      />,
    );

    expect(getByTestId("notebook-option-batch-batch_old")).not.toHaveAttribute("open");
    expectContent("notebook-option-batch-batch_old", "Previous option batch");
    expect(getByTestId("notebook-option-batch-batch_current")).toHaveAttribute("open");
    expectContent("notebook-option-batch-batch_current", "Current option batch");
  });

  it("orders batches by generation time and labels only the newest batch as current", () => {
    const base = canonicalOptionRevision();
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [
            {
              ...base,
              option_id: "opt_old",
              batch_id: "batch_old",
              created_at: "2026-07-22T10:00:00+00:00",
              freshness_status: "stale",
            },
            {
              ...base,
              option_id: "opt_new",
              batch_id: "batch_new",
              created_at: "2026-07-22T12:00:00+00:00",
              freshness_status: "fresh",
            },
            {
              ...base,
              option_id: "opt_middle",
              batch_id: "batch_middle",
              created_at: "2026-07-22T11:00:00+00:00",
              freshness_status: "stale",
            },
          ],
          currentBatchId: "batch_new",
        })}
      />,
    );

    const batches = screen.getAllByTestId(/^notebook-option-batch-/);
    expect(batches.map((batch) => batch.dataset.testid)).toEqual([
      "notebook-option-batch-batch_new",
      "notebook-option-batch-batch_middle",
      "notebook-option-batch-batch_old",
    ]);
    expect(screen.getAllByText("Current option batch")).toHaveLength(1);
    expectContent("notebook-option-batch-batch_old", "Previous option batch");
    expectContent("notebook-option-batch-batch_middle", "Previous option batch");
    expectContent("notebook-option-batch-batch_new", "Current option batch");
  });

  it("labels the batch the server reports as current, even when another was created later", () => {
    const base = canonicalOptionRevision();
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [
            { ...base, option_id: "opt_server", batch_id: "batch_server", created_at: "2026-07-22T10:00:00+00:00" },
            { ...base, option_id: "opt_later", batch_id: "batch_later", created_at: "2026-07-22T12:00:00+00:00" },
          ],
          currentBatchId: "batch_server",
        })}
      />,
    );

    const batches = screen.getAllByTestId(/^notebook-option-batch-/);
    expect(batches.map((batch) => batch.dataset.testid)).toEqual([
      "notebook-option-batch-batch_server",
      "notebook-option-batch-batch_later",
    ]);
    expect(batches[0]).toHaveAttribute("open");
    expect(batches[0]).toHaveTextContent("Current option batch");
    expect(batches[1]).not.toHaveAttribute("open");
    expect(batches[1]).toHaveTextContent("Previous option batch");
  });

  it("calls no batch current when the server reports none", () => {
    const base = canonicalOptionRevision();
    render(
      <PlanComparisonWorkspace
        view={ready({
          options: [{ ...base, option_id: "opt_a", batch_id: "batch_a" }],
          currentBatchId: null,
        })}
      />,
    );

    expect(screen.queryByText("Current option batch")).toBeNull();
    expect(getByTestId("notebook-option-batch-batch_a")).not.toHaveAttribute("open");
  });

  it("keeps replan out of the header because the goal composer owns it", () => {
    const onReplan = vi.fn();
    render(<PlanComparisonWorkspace view={ready()} onReplan={onReplan} />);

    expectNoTestId("notebook-replan-options");
    expect(onReplan).not.toHaveBeenCalled();
  });

  it("always keeps the context slice visible next to the options", () => {
    render(<PlanComparisonWorkspace view={ready()} />);
    expectContent("context-omission-artifact_summaries", "5 of 59 included");
  });

  it("opens a materialized Draft inside the project Graph with Notebook context", () => {
    render(
      <PlanComparisonWorkspace
        projectRoot="/tmp/project"
        view={ready({
          materialization: draftReceiptFixture({
            materialization_id: "mat_1",
            freshness_dependency_fingerprint: "fresh1:x",
            draft_id: "draft_genesis",
            draft_hash: "sha256:draft",
            dataset_upload_sha256: "a".repeat(64),
          }),
        })}
      />,
    );

    const href = screen.getByRole("link", { name: "Open Draft in Graph" }).getAttribute("href");
    expect(href).toContain(`/p/${rootToSlug("/tmp/project")}/graph`);
    const url = new URL(href!, "http://localhost");
    expect(url.searchParams.get("view")).toBe("graph");
    expect(url.searchParams.get("notebook")).toBe("nb_0001");
    expect(url.searchParams.get("active")).toBe("draft:draft_genesis:model_1");
    expect(url.searchParams.get("focus")).toBe("draft:draft_genesis:model_1");
  });

  it("uses a rerun-child Draft node key without inventing a genesis model node", () => {
    render(
      <PlanComparisonWorkspace
        projectRoot="/tmp/project"
        view={ready({
          materialization: draftReceiptFixture({
            materialization_id: "mat_2",
            freshness_dependency_fingerprint: "fresh1:x",
            draft_id: "draft_rerun",
            draft_hash: "sha256:draft",
            draft_execution_mode: "rerun_child",
            source_run_id: "run_1",
            source_model_node_id: "model:1",
            source_op_node_id: "model:1",
            source_node_hash: "hash_1",
            source_forest_node_key: "hash_1::model:1",
            source_context_fingerprint: "nocv1:source",
            dataset_upload_sha256: null,
          }),
        })}
      />,
    );

    const href = screen.getByRole("link", { name: "Open Draft in Graph" }).getAttribute("href");
    const url = new URL(href!, "http://localhost");
    expect(url.searchParams.get("active")).toBe("draft:draft_rerun");
    expect(url.searchParams.get("focus")).toBe("draft:draft_rerun");
  });

  it("offers the selected-text actions when text is selected", () => {
    const onSaveNote = vi.fn();
    render(
      <PlanComparisonWorkspace
        view={ready({
          selection: {
            text: "structure at lag 12",
            source_label: "agent message nar_2",
            source_ref: "narrative:nar_2",
          },
        })}
        onSelectionSaveNote={onSaveNote}
      />,
    );
    expectContent("notebook-selection-actions", "structure at lag 12");
  });

  it("captures a browser selection from a narrative entry with a typed source ref", () => {
    const onTextSelection = vi.fn();
    const getSelection = vi.spyOn(window, "getSelection").mockReturnValue({
      toString: () => "structure at lag 12",
      anchorNode: document.createTextNode("structure at lag 12"),
    } as unknown as Selection);

    render(<PlanComparisonWorkspace view={ready()} onTextSelection={onTextSelection} />);
    const narrative = getByTestId("narrative-nar_2");
    narrative.appendChild(document.createTextNode("structure at lag 12"));
    fireEvent.mouseUp(narrative);

    expect(onTextSelection).toHaveBeenCalledWith(
      {
        text: "structure at lag 12",
        source_label: "agent message nar_2",
        source_ref: "narrative:nar_2",
      },
      { top: 8, left: 0 },
    );
    getSelection.mockRestore();
  });
});
