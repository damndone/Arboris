import {
  clickButton, expectButton, expectContent, expectDisabledButton, expectNoTestId, expectNoText,
  expectTestId, expectText, expectVisibleText, getButton, getByTestId, queryByTestId,
} from "../../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createHash, webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import { AgentPanel, toolStatusLine } from "./AgentPanel";
import { toOperationStatus } from "./agentSurfaceHelpers";
import {
  AgentSurfaceContext,
  type AgentSurfaceContextValue,
} from "./AgentSurfaceContext";
import type { AgentHierarchyNode, AgentMessage, AgentNavigationRef } from "./agentTypes";
import { modelFields, navigationFixture, proposalRevision, agentMessageFixture, agentProposalFixture, llmModelFixture } from "../../apiFixtures";

function entry(entry_id: string, role: AgentMessage["role"], content: string, fields: Partial<AgentMessage> = {}) {
  return agentMessageFixture({ entry_id, role, content, ...fields });
}

function value(overrides: Partial<AgentSurfaceContextValue> = {}): AgentSurfaceContextValue {
  return {
    messages: [
      entry("u1", "user", "检查 active head"),
      entry("a1", "assistant", "发现一个待确认的风险。", { stop_reason: "stop" }),
    ],
    prompt: "",
    setPrompt: vi.fn(),
    sendPrompt: vi.fn(),
    abortTurn: vi.fn(),
    isSubmitting: false,
    error: null,
    scopeLabel: "Current chain · run-a",
    contextUsedTokens: 2_048,
    contextWindowTokens: 32_000,
    contextPercent: 6.4,
    model: "deepseek-v4-flash",
    modelOptions: [llmModelFixture(modelFields("DeepSeek V4 Flash", "deepseek-v4-flash", 32_000))],
    setModel: vi.fn(),
    sessionStatus: "idle",
    activeOperation: null,
  proposals: [],
  confirmationBusyId: null,
    confirmProposal: vi.fn(),
    declineProposal: vi.fn(),
    reviseProposal: vi.fn(),
    forkFromMessage: vi.fn(),
    navigationLinks: [],
    hierarchy: null,
  eventCursor: 0,
  lastEventType: null,
    liveResponseText: "",
    ...overrides,
  };
}

// Public leverage replay, session projection SHA256 de0cd02b0bc64e4f8dd3fbb541be100d1c746ebcb1cd889a7d4c5ee4c7fe3388.
const recordedToolNavigation: AgentNavigationRef[] = [
  {
    "kind": "proposal",
    "id": "proposal_2006a1c0fcfe4b7ab4f874b8769b08d7",
    "label": "Proposal proposal_2006a1c0fcfe4b7ab4f874b8769b08d7",
    "relation": "audit",
    "available": true,
    "href": {
      "view": "agent",
      "session_id": "agent_chain_a4dc89f57c224a2cbdfb01add1941870",
      "proposal_id": "proposal_2006a1c0fcfe4b7ab4f874b8769b08d7"
    }
  },
  {
    "kind": "graph_node",
    "id": "216323ff831a20e1a096ee3060b4e137fa8b6f88999e691de995a98538c338ef::model:ols_1",
    "label": "Source model:ols_1",
    "relation": "source",
    "available": true,
    "href": {
      "view": "graph",
      "run_id": "20261029_040736_004116_47b20a4f",
      "node_ref": "model:ols_1",
      "forest_node_key": "216323ff831a20e1a096ee3060b4e137fa8b6f88999e691de995a98538c338ef::model:ols_1",
      "node_hash": "216323ff831a20e1a096ee3060b4e137fa8b6f88999e691de995a98538c338ef"
    }
  },
  {
    "kind": "run",
    "id": "20261029_040913_735959_317312a4",
    "label": "Child run 20261029_040913_735959_317312a4",
    "relation": "child",
    "available": true,
    "href": {
      "view": "graph",
      "run_id": "20261029_040913_735959_317312a4",
      "session_id": "session_chain_8c8cf6f0bc28e9982f56c71b3cb2c197"
    }
  },
  {
    "kind": "fork",
    "id": "fork_8c8cf6f0bc28e9982f56c71b3cb2c197",
    "label": "Fork fork_8c8cf6f0bc28e9982f56c71b3cb2c197",
    "relation": "child",
    "available": true,
    "href": {
      "view": "graph",
      "fork_id": "fork_8c8cf6f0bc28e9982f56c71b3cb2c197",
      "run_id": "20261029_040913_735959_317312a4"
    }
  },
  {
    "kind": "chain",
    "id": "chain_8c8cf6f0bc28e9982f56c71b3cb2c197",
    "label": "Chain chain_8c8cf6f0bc28e9982f56c71b3cb2c197",
    "relation": "child",
    "available": true,
    "href": {
      "view": "agent",
      "chain_id": "chain_8c8cf6f0bc28e9982f56c71b3cb2c197",
      "session_id": "session_chain_8c8cf6f0bc28e9982f56c71b3cb2c197"
    }
  },
  {
    "kind": "agent_session",
    "id": "session_chain_8c8cf6f0bc28e9982f56c71b3cb2c197",
    "label": "Agent session_chain_8c8cf6f0bc28e9982f56c71b3cb2c197",
    "relation": "child",
    "available": true,
    "href": {
      "view": "agent",
      "session_id": "session_chain_8c8cf6f0bc28e9982f56c71b3cb2c197"
    }
  },
  {
    "kind": "operation",
    "id": "oprec_0e2f4a619720bce2f6906dbf",
    "label": "model.rerun · completed",
    "relation": "audit",
    "available": true,
    "href": {
      "view": "agent",
      "session_id": "agent_chain_a4dc89f57c224a2cbdfb01add1941870",
      "operation_record_id": "oprec_0e2f4a619720bce2f6906dbf"
    }
  },
  {
    "kind": "diff",
    "id": "oprec_0e2f4a619720bce2f6906dbf",
    "label": "Diff · input_diff.v1",
    "relation": "result",
    "available": true,
    "href": {
      "view": "agent",
      "session_id": "agent_chain_a4dc89f57c224a2cbdfb01add1941870",
      "operation_record_id": "oprec_0e2f4a619720bce2f6906dbf",
      "diff": "1"
    }
  }
];

function panelWithContext(context: AgentSurfaceContextValue) {
  return (
    <AgentSurfaceContext.Provider value={context}>
      <AgentPanel runId="run-a" projectRoot="/proj" />
    </AgentSurfaceContext.Provider>
  );
}

describe("toolStatusLine — public failure summaries", () => {
  it("shows the first usable public tool error message with a bounded length", () => {
    const line = toolStatusLine(JSON.stringify({ ok: false, error: "ToolVisibleError", error_details: [
      { message: " " }, { message: `The requested result artifact is unavailable.\n${"x".repeat(500)}` }, { message: "SECOND_DETAIL" },
    ] }), "inspect_model_result");
    expect(line).toContain("inspect_model_result ✗ ToolVisibleError");
    expect(line).toContain("The requested result artifact is unavailable.");
    expect(line).not.toContain("SECOND_DETAIL");
    expect(line).not.toContain("\n");
    expect(line.length).toBeLessThanOrEqual(300);
  });

  it("reports a rejected plan save and its inner error even when the envelope is ok", () => {
    const line = toolStatusLine(JSON.stringify({ ok: true, output: { saved: false, error: "Approval criteria cannot be changed after execution." } }), "update_plan");
    expect(line).toContain("✗ not saved");
    expect(line).toContain("Approval criteria cannot be changed after execution.");
    expect(line).not.toContain("✓");
  });

  it("reports unavailable declared public result views without claiming success", () => {
    for (const output of [
      { available: false, reason: "ARMA_GARCH_PUBLIC_ARTIFACTS_UNAVAILABLE" },
      { time_series_summary: { available: false, reason_code: "TIME_SERIES_MODEL_IDENTITY_CONFLICT" } },
      { artifact_evidence: { available: false, reason: "This artifact type has no registered public Agent result view. Read model estimates with inspect_project_model_coefficients using run_ids [\"run-source\"]." } },
    ]) {
      const line = toolStatusLine(JSON.stringify({ ok: true, output }), "artifact_evidence" in output ? "inspect_operation_artifact" : "inspect_model_result");
      expect(line).toContain("✗ result unavailable");
      expect(line).toMatch(/ARMA_GARCH_PUBLIC_ARTIFACTS_UNAVAILABLE|TIME_SERIES_MODEL_IDENTITY_CONFLICT|inspect_project_model_coefficients using run_ids \["run-source"\]/);
      expect(line).not.toContain("✓");
    }
  });
});

describe("AgentPanel — sandboxed program output", () => {
  const codeOperation = {
    record_id: "oprec_code_1",
    operation_id: "code.execute",
    status: "completed",
    target_run_id: null,
    stdout: "wage mean: 34.5\nrows in: 30\n",
    postEstimationResults: [],
    diff_ref: null,
    verification: { passed: true },
    diffFocused: false,
  };

  it("shows what the sandboxed code printed, in the terminal panel", () => {
    render(panelWithContext(value({ activeOperation: codeOperation })));

    const stdout = getByTestId("agent-operation-stdout");
    expect(stdout).toHaveTextContent("wage mean: 34.5");
    expect(stdout).toHaveTextContent("rows in: 30");
    expectContent("agent-operation-status", "code.execute · completed");
    expect(screen.getByRole("log")).toContainElement(stdout);
    expect(stdout).not.toBeVisible();
    fireEvent.click(screen.getByText("Program output"));
    expect(stdout).toBeVisible();
  });

  it("renders no stdout line for operations that printed nothing", () => {
    render(panelWithContext(value({ activeOperation: { ...codeOperation, stdout: null } })));

    expectNoTestId("agent-operation-stdout");
    expectNoTestId("agent-operation-status");
    expect(screen.queryByLabelText("Operation results")).toBeNull();
  });
});

describe("AgentPanel — declared post-estimation results", () => {
  const workflowOperation = {
    record_id: "oprec_workflow_1",
    operation_id: "operation.multi_step",
    status: "completed",
    target_run_id: "run-child",
    stdout: null,
    postEstimationResults: [
      {
        artifact_id: "workflow_model_quadratic_stationary_point_abc",
        artifact_type: "post_estimation",
        operation_id: "model.quadratic_stationary_point",
        run_id: "run-source",
        model_run_id: "run-child",
        workflow_id: "wf-1",
        workflow_step_id: "stationary_point",
        result: {
          schema_version: "workbench.model.quadratic-stationary-point/v1",
          column: "experience",
          stationary_point: 211.59338521178753,
          stationary_point_within_observed_range: false,
          p_value: 9.1e-74,
        },
      },
    ],
    diff_ref: null,
    verification: { passed: true },
    diffFocused: false,
  };

  it("removes an empty completed workflow while keeping the next proposal available", () => {
    render(panelWithContext(value({
      proposals: [agentProposalFixture(proposalRevision())],
      activeOperation: { ...workflowOperation, postEstimationResults: [], target_run_id: null, stdout: "  " },
    })));
    expectNoTestId("agent-operation-status");
    expectButton("Confirm proposal proposal-1");
    expect(screen.getByRole("log")).not.toContainElement(getByTestId("agent-action-rail"));
  });

  it.each(["running", "failed", "interrupted", "blocked"])("keeps %s operations visible in the transcript", status => {
    render(panelWithContext(value({
      activeOperation: { ...workflowOperation, postEstimationResults: [], target_run_id: null, status },
    })));
    const operation = getByTestId("agent-operation-status");
    expect(operation).toBeVisible();
    expect(operation).toHaveTextContent(status);
    expect(screen.getByRole("log")).toContainElement(operation);
  });

  it("puts a failed operation's cause on its receipt and offers one fix", () => {
    const sendPrompt = vi.fn();
    const settled = (id: string) => agentProposalFixture(proposalRevision({ proposal_id: id, status: "confirmed" }));
    render(panelWithContext(value({
      sendPrompt,
      messages: [agentMessageFixture({ entry_id: "u1", role: "user", content: "Fit it", at: "2026-01-01T00:00:00Z" })],
      proposals: [settled("proposal-1"), settled("proposal-2")],
      failedProposals: { "proposal-1": "The first cause.", "proposal-2": "The controls are absorbed." },
      activeOperation: { ...workflowOperation, status: "failed", failure: "The controls are absorbed.", postEstimationResults: [],
        proposal: { proposal_id: "proposal-2", session_id: "session-a", revision: 1, fingerprint: "fp" } },
    })));
    expectContent("agent-proposal-proposal-2", "Failed");
    expect(screen.getAllByText("The controls are absorbed.")).toHaveLength(1);
    expectText("The first cause.");
    fireEvent.click(screen.getByRole("button", { name: "Fix this" }));
    expect(sendPrompt).toHaveBeenCalledWith(expect.stringContaining("propose a corrected version"));
  });

  it("asks for the fix in the language of the conversation", () => {
    const sendPrompt = vi.fn();
    render(panelWithContext(value({
      sendPrompt,
      messages: [agentMessageFixture({ entry_id: "u1", role: "user", content: "告诉我 dose 的标准误。", at: "2026-01-01T00:00:00Z" })],
      proposals: [agentProposalFixture(proposalRevision({ proposal_id: "proposal-1", status: "confirmed" }))],
      failedProposals: { "proposal-1": "HC3 standard errors do not exist for this model." },
    })));
    fireEvent.click(screen.getByRole("button", { name: "Fix this" }));
    expect(sendPrompt).toHaveBeenCalledWith("上一次分析失败了。请读取记录的原因，只对失败的步骤提出修正方案。");
  });

  it("keeps a verification failure visible even on a completed workflow", () => {
    render(panelWithContext(value({
      activeOperation: { ...workflowOperation, postEstimationResults: [], target_run_id: null, verification: { passed: false } },
    })));
    expect(getByTestId("agent-operation-status")).toBeVisible();
    expectContent("agent-operation-status", "verification failed");
  });

  it("opens matching results from the existing approval receipt without another card", () => {
    const proposal = agentProposalFixture(proposalRevision({
      status: "confirmed", operation_id: workflowOperation.operation_id,
    }));
    render(panelWithContext(value({
      proposals: [proposal],
      activeOperation: toOperationStatus({
        record_id: workflowOperation.record_id, operation_id: proposal.operation_id,
        status: "completed", agent_session_id: proposal.session_id, proposal_id: proposal.proposal_id,
        proposal_revision: proposal.revision, proposal_fingerprint: proposal.fingerprint,
        actor_type: "user", record_type: "state", chain_id: proposal.chain_id, command_id: proposal.command_id,
        changes: proposal.changes, confirmation: {}, confirmation_mode: "explicit", created_at: proposal.created_at,
        updated_at: proposal.created_at, diff_ref: null, error: null, effect_status: "applied", execution: {},
        operation_version: proposal.operation_version, preconditions: proposal.preconditions, projection_status: "completed",
        target: proposal.target, verification: { passed: true }, workflow_confirmation_id: null,
        workflow_id: "wf-1", workflow_plan_fingerprint: null, workflow_step_id: null,
        outputs: { target_run_id: "run-child", post_estimation_results: workflowOperation.postEstimationResults },
      }),
    })));
    const receipt = getByTestId("agent-proposal-proposal-1");
    const output = getByTestId("agent-operation-post-estimation");
    expect(receipt).toContainElement(output);
    expect(output).not.toBeVisible();
    fireEvent.click(within(receipt).getByText("Results"));
    expect(output).toBeVisible();
    expectContent("agent-operation-status", "run-child");
    expectNoTestId("agent-action-rail");
  });

  it("keeps results from other revisions separate from the current receipt", () => {
    const proposal = agentProposalFixture(proposalRevision({
      status: "confirmed", operation_id: workflowOperation.operation_id,
    }));
    render(panelWithContext(value({
      proposals: [proposal],
      activeOperation: { ...workflowOperation, proposal: { ...proposal, revision: proposal.revision + 1 } },
    })));
    const output = getByTestId("agent-operation-post-estimation");
    expect(getByTestId("agent-proposal-proposal-1")).not.toContainElement(output);
    expect(screen.getByRole("log")).toContainElement(output);
    fireEvent.click(screen.getByText("Results of 1 step"));
    expect(output).toBeVisible();
  });

  it("answers the question in the transcript instead of only reporting completion", () => {
    render(panelWithContext(value({ activeOperation: workflowOperation })));

    const results = getByTestId("agent-operation-post-estimation");
    expect(results).toHaveTextContent("Quadratic stationary point");
    expect(results).toHaveTextContent("stationary point: 211.5934");
    expect(results).toHaveTextContent("p value: < 0.001");
    expect(results).not.toHaveTextContent("p value: 0.0000");
    // The out-of-range flag is what separates a number from a claim.
    expect(results).toHaveTextContent("stationary point within observed range: no");
    expect(results).not.toHaveTextContent("workbench.model.quadratic");
  });

  it("shows a nested evidence packet as readable lines, never as raw JSON", () => {
    const evidence = {
      ...workflowOperation.postEstimationResults[0],
      artifact_id: "workflow_test_evidence",
      operation_id: "test.evidence",
      workflow_step_id: "paired",
      result: {
        family: "evidence",
        result: {
        payload_schema: "workbench.statistics.evidence-packet",
        producer: { component: "workbench.statistical_tests" },
        dataset_ref: { dataset_sha256: null },
        correction_scope: "advanced_evidence_family",
        results: [{
          test_id: "paired_t_test:a:b",
          test_type: "paired_t_test",
          nobs: 197,
          statistic: 2.05588,
          p_value: 0.04126,
          p_value_corrected: 0.0825,
          effect_size: { effect_size_name: "mean_paired_difference", value: 4.0863 },
          warnings: [],
          source_id: "statistical_tests.evidence.paired_t_test.a.b",
        }],
        },
      },
    };
    render(panelWithContext(value({ activeOperation: { ...workflowOperation, postEstimationResults: [evidence] } })));

    const results = getByTestId("agent-operation-post-estimation");
    expect(results).toHaveTextContent("test type: paired_t_test · nobs: 197 · statistic: 2.0559 · p value: 0.041");
    expect(results).toHaveTextContent("effect size: mean_paired_difference 4.0863");
    expect(results).not.toHaveTextContent("{");
    expect(results).not.toHaveTextContent("workbench.statistics");
    expect(results).not.toHaveTextContent("paired_t_test:a:b");
  });

  it("renders no result line when the operation declared none", () => {
    render(panelWithContext(value({
          activeOperation: { ...workflowOperation, postEstimationResults: [] },
        })));

    expectNoTestId("agent-operation-post-estimation");
  });
});

describe("AgentPanel", () => {
  it.each([
    ["tool_execution_start", "Waiting for the model"],
    ["tool_execution_end", "Waiting for the model"],
    ["message_update", "Writing"],
  ])("distinguishes observable activity for %s", (lastEventType, expected) => {
    render(panelWithContext(value({ sessionStatus: "running", lastEventType })));
    expect(getByTestId("agent-execution-trace")).toHaveTextContent(expected);
  });

  it("follows a growing public tool activity only while the reader stays at the transcript bottom", () => {
    const first = { session_id: "saved", command_id: "command", tool_call_id: "first", tool_id: "inspect_node_context" };
    const second = { ...first, tool_call_id: "second", tool_id: "inspect_data_schema" };
    const context = value({ sessionStatus: "running", activeToolCalls: [first] });
    const view = render(panelWithContext(context));
    const transcript = screen.getByRole("log", { name: /Agent transcript/ });
    Object.defineProperties(transcript, { clientHeight: { configurable: true, value: 100 }, scrollHeight: { configurable: true, value: 500 } });
    transcript.scrollTop = 400;
    fireEvent.scroll(transcript);
    Object.defineProperty(transcript, "scrollHeight", { configurable: true, value: 620 });
    view.rerender(panelWithContext({ ...context, activeToolCalls: [first, second] }));
    expect(transcript.scrollTop).toBe(620);

    transcript.scrollTop = 180;
    fireEvent.scroll(transcript);
    Object.defineProperty(transcript, "scrollHeight", { configurable: true, value: 740 });
    view.rerender(panelWithContext({ ...context, activeToolCalls: [second] }));
    expect(transcript.scrollTop).toBe(180);
  });

  it("retains an entire long public tool label in the working row", () => {
    const toolId = `inspect_${"longlabel".repeat(16)}`;
    render(panelWithContext(value({ sessionStatus: "running", lastEventType: "tool_execution_start",
      activeToolCalls: [{ session_id: "saved", command_id: "command", tool_call_id: "long", tool_id: toolId }],
    })));
    expect(getByTestId("agent-execution-trace")).toHaveTextContent(toolId.replace("inspect_", "").replace(/_/g, " "));
  });

  it("shows a prepared plan proposal as waiting for the Agent to link it", () => {
    render(panelWithContext(value({ messages: [
      entry("u1", "user", "Plan an IV estimate."),
      entry("t1", "tool", JSON.stringify({ ok: true, output: {
          prepared: true,
          proposal_ref: { proposal_id: "prepared-iv", revision: 1, fingerprint: "fingerprint" },
          operation_ids: ["model.genesis"],
          guidance: "Bind proposal_ref to a plan step with update_plan. This request has not executed.",
        } }), { name: "run_operation", activity: { target: "Estimate iv_2sls", seconds: null } }),
    ] })));

    const receipt = getByTestId("agent-message-tool");
    expect(receipt).toHaveTextContent("Prepared a proposal for Estimate iv_2sls");
    expect(receipt).toHaveTextContent("Waiting for the Agent to link it to a plan step");
    expect(receipt).not.toHaveTextContent(/✓|Ran|Waiting for your confirmation/);
    expect(screen.queryByRole("button", { name: /Confirm proposal/ })).not.toBeInTheDocument();
  });

  it("keeps a previous turn's terminal failure visible after a follow-up is recorded", () => {
    render(panelWithContext(value({ messages: [
      entry("u1", "user", "First task"),
      entry("t1", "tool", '{"ok":true}'),
      entry("a1", "assistant", "Partial result", { stop_reason: "stop" }),
      entry("a2", "assistant", "Timed out", { stop_reason: "error", error: "agent_timeout" }),
      entry("u2", "user", "Continue"),
    ] })));
    expectContent("agent-reasoning-u1", "Stopped");
    expect(getByTestId("agent-reasoning-u1")).not.toHaveTextContent("Worked ·");
  });

  it("says a turn was stopped when the stop left no reply", () => {
    render(panelWithContext(value({ messages: [
      entry("u1", "user", "Task"),
      entry("a1", "assistant", "", { stop_reason: "aborted" }),
    ] })));
    expectContent("agent-turn-stopped", "Stopped");
  });

  it("does not invent zero elapsed time or a final-answer phase for external model requests", () => {
    render(panelWithContext(value({ sessionStatus: "running", lastEventType: "message_start" })));
    expectContent("agent-execution-trace", "Waiting for the model");
    expectContent("agent-execution-trace", "Elapsed time unavailable");
    expect(getByTestId("agent-turn-progress")).not.toHaveTextContent("0s");
  });

  it("shows elapsed time and observable activity without a private-reasoning banner", () => {
    render(panelWithContext(value({
        isSubmitting: true,
        activeTurnStartedAt: Date.now() - 4_000,
        lastEventType: "tool_call",
      })));

    expectContent("agent-turn-progress", /Working · 4s/);
    expectNoText(/private reasoning is not displayed/i);
    expectContent("agent-execution-trace", "Waiting for the model");
  });

  it("shows an actionable provider failure without leaving the turn marked as working", () => {
    render(panelWithContext(value({
        sessionStatus: "failed",
        messages: [
          entry("u1", "user", "Prepare a workflow"),
          entry("a1", "assistant", "", { stop_reason: "error", error: "LLMUpstreamError" }),
        ],
      })));

    expectNoTestId("agent-turn-progress");
    expectContent("agent-turn-error", "The configured provider did not return a usable response");
    expectContent("agent-turn-error", "Completed operations and results remain recorded");
  });

  it("guides an output-limited turn to its own receipts and exactly bound operation without continuing", () => {
    const openNavigation = vi.fn().mockReturnValue(true);
    const context = value({ sessionStatus: "failed", openNavigation, resumeTurn: vi.fn(), continueTurn: vi.fn(), messages: [
      entry("old-user", "user", "Earlier work"),
      entry("old-tool", "tool", JSON.stringify({ ok: true, output: { operation: { record_id: "old-operation", status: "completed" } } })),
      entry("old-answer", "assistant", "Earlier work recorded.", { stop_reason: "stop" }),
      entry("current-user", "user", "Finish this report"),
      entry("current-tool", "tool", JSON.stringify({ ok: true, output: { operation: { record_id: "current-operation", status: "completed" } } }), { name: "run_operation", navigation: [
        navigationFixture("operation", "old-operation", "Earlier operation", "audit", {
          view: "agent",
          operation_record_id: "old-operation",
        }),
        navigationFixture("operation", "current-operation", "Current recorded operation", "audit", {
          view: "agent",
          operation_record_id: "current-operation",
        }),
      ] }),
      // Actual terminal metadata from the v3 IV recording (source SHA256 e7623e540ddf26f5825a1ee1695d2b5d128aa781e10f08d7bdb94119fda6c84a).
      entry("6e5b49a69da34aa18da4010b86f21288", "assistant", "本次回复达到模型输出上限，没有写完，不能作为完整回答；其中的数字尚未核验。", { stop_reason: "error", error: "provider_output_limit" }),
    ] });
    render(panelWithContext(context));
    const callout = getByTestId("agent-turn-error");
    expect(callout).toHaveTextContent("The model reached its response limit before finishing");
    const current = getByTestId("agent-reasoning-current-user");
    const old = getByTestId("agent-reasoning-old-user");
    const scroll = vi.fn();
    Object.defineProperty(current, "scrollIntoView", { configurable: true, value: scroll });
    fireEvent.click(current.querySelector("summary")!);
    expect(current).not.toHaveAttribute("open");
    fireEvent.click(within(callout).getByRole("button", { name: "Review recorded steps" }));
    expect(current).toHaveAttribute("open");
    expect(current.querySelector("summary")).toHaveFocus();
    expect(scroll).toHaveBeenCalled();
    expect(old).not.toHaveAttribute("open");
    fireEvent.click(within(callout).getByRole("button", { name: "Open recorded operation" }));
    expect(openNavigation).toHaveBeenCalledWith(context.messages[4].navigation[1]);
    expectVisibleText("本次回复达到模型输出上限，没有写完，不能作为完整回答；其中的数字尚未核验。");
    expect(context.sendPrompt).not.toHaveBeenCalled();
    expect(context.resumeTurn).not.toHaveBeenCalled();
    expect(context.continueTurn).not.toHaveBeenCalled();
  });

  it("offers the stopped reply when this turn has no receipts instead of linking historical work", () => {
    const context = value({ sessionStatus: "failed", openNavigation: vi.fn(), messages: [
      entry("old-user", "user", "Earlier work"),
      entry("old-tool", "tool", JSON.stringify({ ok: true, output: { operation: { record_id: "old-operation", status: "completed" } } }), { navigation: [
        navigationFixture("operation", "old-operation", "Earlier operation", "audit", {
          view: "agent",
          operation_record_id: "old-operation",
        }),
      ] }),
      entry("old-answer", "assistant", "Earlier work recorded.", { stop_reason: "stop" }),
      entry("current-user", "user", "A new task"),
      entry("current-error", "assistant", "The request timed out before a result was recorded.", { stop_reason: "error", error: "agent_timeout" }),
    ] });
    render(panelWithContext(context));
    const callout = getByTestId("agent-turn-error");
    expect(callout).toHaveTextContent("The time limit was reached before the request finished");
    expect(callout).toHaveTextContent("No tool receipts are recorded in this turn");
    expect(within(callout).queryByRole("button", { name: "Review recorded steps" })).not.toBeInTheDocument();
    expect(within(callout).queryByRole("button", { name: "Open recorded operation" })).not.toBeInTheDocument();
    const reply = document.querySelector<HTMLElement>('[data-entry-id="current-error"]')!;
    const scroll = vi.fn();
    Object.defineProperty(reply, "scrollIntoView", { configurable: true, value: scroll });
    fireEvent.click(within(callout).getByRole("button", { name: "Review stopped reply" }));
    expect(reply).toHaveFocus();
    expect(scroll).toHaveBeenCalled();
    expect(context.openNavigation).not.toHaveBeenCalled();
    expect(context.sendPrompt).not.toHaveBeenCalled();
  });

  it("keeps unreadable stopped-turn receipts explicit and offers no unbound operation", () => {
    render(panelWithContext(value({ sessionStatus: "failed", openNavigation: vi.fn(), messages: [
      entry("user", "user", "Finish the analysis"),
      entry("broken-tool", "tool", "Unreadable receipt body", { name: "inspect_model_result", navigation: [
        navigationFixture("operation", "old-operation", "Unbound operation", "audit", {
          view: "agent",
          operation_record_id: "old-operation",
        }),
      ] }),
      entry("error", "assistant", "Stopped with work unfinished.", { stop_reason: "error", error: "analysis_recovery_limit" }),
    ] })));
    const callout = getByTestId("agent-turn-error");
    expect(callout).toHaveTextContent("Some receipt details could not be read");
    expectContent("agent-message-tool", "Unreadable receipt body");
    expect(within(callout).getByRole("button", { name: "Review recorded steps" })).toBeEnabled();
    expect(within(callout).queryByRole("button", { name: "Open recorded operation" })).not.toBeInTheDocument();
  });

  it("does not offer an unavailable recorded operation as a recovery result", () => {
    render(panelWithContext(value({ sessionStatus: "failed", openNavigation: vi.fn(), messages: [
      entry("user", "user", "Finish the analysis"),
      entry("tool", "tool", JSON.stringify({ ok: true, output: { operation: { record_id: "missing-operation", status: "completed" } } }), { name: "run_operation", navigation: [
        { kind: "operation", id: "missing-operation", label: "Missing operation", relation: "audit", available: false, reason: "The operation record is unavailable", href: { view: "agent", operation_record_id: "missing-operation" } },
      ] }),
      entry("error", "assistant", "Stopped.", { stop_reason: "error", error: "agent_timeout" }),
    ] })));
    expect(within(getByTestId("agent-turn-error")).getByRole("button", { name: "Review recorded steps" })).toBeEnabled();
    expect(within(getByTestId("agent-turn-error")).queryByRole("button", { name: "Open recorded operation" })).not.toBeInTheDocument();
  });

  it("does not link an operation when the navigation target disagrees with this turn's receipt", () => {
    render(panelWithContext(value({ sessionStatus: "failed", openNavigation: vi.fn(), messages: [
      entry("user", "user", "Finish the analysis"),
      entry("tool", "tool", JSON.stringify({ ok: true, output: { operation: { record_id: "current-operation" } } }), { navigation: [
        navigationFixture("operation", "current-operation", "Mismatched operation", "audit", {
          view: "agent",
          operation_record_id: "old-operation",
        }),
      ] }),
      entry("error", "assistant", "Stopped.", { stop_reason: "error", error: "agent_timeout" }),
    ] })));
    const callout = getByTestId("agent-turn-error");
    expect(within(callout).getByRole("button", { name: "Review recorded steps" })).toBeEnabled();
    expect(within(callout).queryByRole("button", { name: "Open recorded operation" })).not.toBeInTheDocument();
  });

  it("keeps a failed viewing action visible without starting recovery or analysis", () => {
    const context = value({ sessionStatus: "failed", openNavigation: vi.fn().mockReturnValue(false), resumeTurn: vi.fn(), continueTurn: vi.fn(), messages: [
      entry("user", "user", "Finish the analysis"),
      entry("tool", "tool", JSON.stringify({ ok: true, output: { operation: { record_id: "current-operation" } } }), { navigation: [
        navigationFixture("operation", "current-operation", "Recorded operation", "audit", {
          view: "agent",
          operation_record_id: "current-operation",
        }),
      ] }),
      entry("error", "assistant", "Stopped.", { stop_reason: "error", error: "agent_timeout" }),
    ] });
    render(panelWithContext(context));
    const callout = getByTestId("agent-turn-error");
    fireEvent.click(within(callout).getByRole("button", { name: "Open recorded operation" }));
    expect(within(callout).getByRole("alert")).toHaveTextContent("The recorded operation could not be opened");
    expect(context.sendPrompt).not.toHaveBeenCalled();
    expect(context.resumeTurn).not.toHaveBeenCalled();
    expect(context.continueTurn).not.toHaveBeenCalled();
  });

  it.each(["agent_timeout", "tool_runtime_error"])("retains completed work when reporting %s", error => {
    render(panelWithContext(value({messages: [
      entry("u1", "user", "Fit the model."),
      entry("t1", "tool", JSON.stringify({ok: true, output: {executed: true}}), { name: "run_operation" }),
      agentMessageFixture({entry_id: "a1", role: "assistant", content: "", stop_reason: "error", error}),
    ]})));
    expectContent("agent-turn-error", "Completed operations and results remain recorded");
    expect(getByTestId("agent-turn-error")).not.toHaveTextContent(/nothing.*was changed/i);
    expectContent("agent-reasoning-u1", "Ran an operation");
  });

  it("explains a budget yield without claiming another request timed out or automatically continuing", () => {
    const context = value({ sessionStatus: "blocked", continueTurn: vi.fn(), resumeTurn: vi.fn(), messages: [
      entry("u1", "user", "Inspect the saved analysis."),
      entry("t1", "tool", JSON.stringify({ ok: true, output: { summary: "The saved model is available." } }), { name: "inspect_result_summary" }),
      entry("a1", "assistant", "Earlier results are saved.", { stop_reason: "error", error: "provider_request_budget" }),
    ] });
    render(panelWithContext(context));
    const callout = getByTestId("agent-turn-error");
    expect(callout).toHaveTextContent("The next model request was not sent");
    expect(callout).toHaveTextContent("Completed operations and results remain recorded");
    expect(callout).not.toHaveTextContent(/timed out|time limit was reached|analysis complete/i);
    expect(context.sendPrompt).not.toHaveBeenCalled();
    expect(context.continueTurn).not.toHaveBeenCalled();
    expect(context.resumeTurn).not.toHaveBeenCalled();
  });

  it.each(["running", "working", "cancelling"])("does not describe an unconfirmed stop as terminal while the restored turn is %s", (sessionStatus) => {
    const error = "Could not confirm a stop. The server may still be running. Retry Stop.";
    render(panelWithContext(value({ isSubmitting: false, sessionStatus, error })));
    expect(queryByTestId("agent-turn-error")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(error);
    expectNoText(/The Agent stopped before completing/);
    expectButton("Stop Agent");
  });

  it("clears the failure once a later turn in the session answers", () => {
    render(panelWithContext(value({
        sessionStatus: "completed",
        messages: [
          entry("u1", "user", "Is the gap significant?"),
          entry("a1", "assistant", "", { stop_reason: "error", error: "LLMUpstreamError:upstream_503" }),
          entry("u2", "user", "Try again"),
          entry("a2", "assistant", "Yes, t = 8.03, p < 0.001.", { stop_reason: "stop" }),
        ],
      })));

    expectNoTestId("agent-turn-error");
  });

  it("reads a provider failure that carries its upstream status as a provider failure", () => {
    render(panelWithContext(value({
        sessionStatus: "failed",
        messages: [
          entry("u1", "user", "Is the gap significant?"),
          entry("a1", "assistant", "", { stop_reason: "error", error: "LLMUpstreamError:upstream_503" }),
        ],
      })));

    expectContent("agent-turn-error", "The configured provider did not return a usable response");
  });

  it("distinguishes a terminal tool failure from an upstream provider failure", () => {
    render(panelWithContext(value({
        sessionStatus: "failed",
        messages: [
          entry("u1", "user", "Inspect the model"),
          entry("a1", "assistant", "", { stop_reason: "error", error: "tool_runtime_error" }),
        ],
      })));

    const failure = getByTestId("agent-turn-error");
    expect(failure).toHaveTextContent("tool runtime stopped unexpectedly");
    expect(failure).not.toHaveTextContent("configured provider");
  });

  it("shows a refused approval as itself beside the composer, not as a stopped Agent", () => {
    render(panelWithContext(value({
      error: "This plan is out of date (goal or mode changed). Recheck it before running.",
      errorFromTurn: false,
      messages: [entry("u1", "user", "Plan it"),
        entry("a1", "assistant", "A proposal is ready.", { stop_reason: "proposal_ready" })],
    })));
    expect(queryByTestId("agent-turn-error")).not.toBeInTheDocument();
    expectNoText(/The Agent stopped before completing/);
    expect(screen.getByRole("alert")).toHaveTextContent(/^This plan is out of date \(goal or mode changed\)\. Recheck it before running\.$/);
  });

  it.each([
    ["turn_ended", /^Turn ended\. Completed operations and results remain recorded; nothing was rerun\.$/],
    ["turn_ended_mid_step", /^Turn ended\. .*nothing was rerun\. The step that was running when it stopped may have saved results; review them before continuing\.$/],
  ])("says an ended turn (%s) reran nothing", (error, wording) => {
    render(panelWithContext(value({
      messages: [entry("u1", "user", "Plan it"),
        agentMessageFixture({ entry_id: "a1", role: "assistant", content: "", stop_reason: "error", error })],
    })));
    expect(getByTestId("agent-turn-error").querySelector("span")).toHaveTextContent(wording);
  });

  it("shows a failed turn once, in the conversation", () => {
    render(panelWithContext(value({
      error: "Request failed with status 500",
      errorFromTurn: true,
      messages: [entry("u1", "user", "Plan it")],
    })));
    expectContent("agent-turn-error", "The Agent stopped before completing the request (Request failed with status 500).");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps a historical step-budget stop accurate when a proposal is pending", () => {
    render(panelWithContext(value({
        sessionStatus: "blocked",
        messages: [
          entry("u1", "user", "Prepare a workflow"),
          entry("a1", "assistant", "", { stop_reason: "error", error: "max_steps_exceeded" }),
        ],
        proposals: [agentProposalFixture(proposalRevision({
          operation_id: "operation.multi_step",
          session_id: "session-a",
          command_id: "command-a",
          target: {},
          preconditions: {},
          changes: { steps: [] },
          evidence_refs: [],
          expected_effect: [],
          risks: [],
          created_at: "2026-07-30T00:00:00Z",
          fingerprint: "sha256:test",
        }))],
      })));

    expectContent("agent-turn-error", "proposal that is still awaiting your review");
    expectContent("agent-turn-error", "will not execute automatically");
    expect(getByTestId("agent-turn-error")).not.toHaveTextContent(
      "Completed operations and results remain recorded",
    );
  });

  it("renders the durable transcript and scope/context summary", () => {
    render(panelWithContext(value()));

    expectTestId("agent-panel");
    expectText("检查 active head");
    expectText("发现一个待确认的风险。");
    expectText(/Current chain · run-a/);
    expect(screen.queryByLabelText("Session status: idle")).not.toBeInTheDocument();
    // Context usage is a hollow ring; the token figures live in its aria-label
    // (and hover tooltip), not as inline summary text.
    expect(getByTestId("agent-context-ring")).toHaveAccessibleName(
      /remaining out of 32,000/i,
    );
  });

  it("renders the transcript as a terminal log with role prompt markers", () => {
    render(panelWithContext(value()));

    const log = screen.getByRole("log", { name: /Agent transcript/ });
    expect(log.className).toContain("wb-agent-terminal");
    const userLine = getByTestId("agent-message-user");
    const agentLine = getByTestId("agent-message-assistant");
    // Terminal form: prompt-marker prefix on the user line, plain output for
    // the agent line — no chat bubbles.
    expect(userLine).toHaveTextContent("❯");
    expect(userLine.className).toContain("wb-agent-terminal-line");
    expect(agentLine.className).toContain("wb-agent-terminal-line");
  });

  it("follows newly appended output only while the transcript is at its bottom", () => {
    const initial = value({
      isSubmitting: true,
      messages: [entry("u1", "user", "检查结果")],
    });
    const { rerender } = render(panelWithContext(initial));
    const transcript = screen.getByRole("log", { name: /Agent transcript/ }) as HTMLDivElement;
    Object.defineProperties(transcript, {
      clientHeight: { configurable: true, value: 100 },
      scrollHeight: { configurable: true, value: 500 },
    });
    transcript.scrollTop = 400;
    fireEvent.scroll(transcript);

    Object.defineProperty(transcript, "scrollHeight", { configurable: true, value: 620 });
    rerender(
      panelWithContext(value({
        isSubmitting: true,
        messages: [
          ...initial.messages,
          entry("a1", "assistant", "这是最新输出。", { stop_reason: "stop" }),
        ],
      })),
    );
    expect(transcript.scrollTop).toBe(620);

    transcript.scrollTop = 180;
    fireEvent.scroll(transcript);
    Object.defineProperty(transcript, "scrollHeight", { configurable: true, value: 740 });
    rerender(
      panelWithContext(value({
        isSubmitting: true,
        messages: [
          ...initial.messages,
          entry("a1", "assistant", "这是最新输出。\n\n补充说明。", { stop_reason: "stop" }),
        ],
      })),
    );
    expect(transcript.scrollTop).toBe(180);
  });

  describe("when something other than the reader changes the transcript's size", () => {
    const observed: { changed: () => void; targets: Element[] }[] = [];
    beforeEach(() => {
      observed.length = 0;
      vi.stubGlobal("ResizeObserver", class {
        entry;
        constructor(callback: () => void) {
          this.entry = { changed: callback, targets: [] as Element[] };
          observed.push(this.entry);
        }
        observe(target: Element) { this.entry.targets.push(target); }
        unobserve() {}
        disconnect() { this.entry.targets = []; }
      });
    });
    afterEach(() => vi.unstubAllGlobals());

    const resized = (target: Element) => act(() => observed.filter(item => item.targets.includes(target)).forEach(item => item.changed()));
    const show = () => {
      render(panelWithContext(value({ messages: [entry("u1", "user", "检查结果"), entry("a1", "assistant", "结果。", { stop_reason: "stop" })] })));
      const transcript = screen.getByRole("log", { name: /Agent transcript/ }) as HTMLDivElement;
      const size = (clientHeight: number, scrollHeight: number) => Object.defineProperties(transcript, {
        clientHeight: { configurable: true, value: clientHeight }, scrollHeight: { configurable: true, value: scrollHeight },
      });
      const reads = (scrollTop: number) => { transcript.scrollTop = scrollTop; fireEvent.scroll(transcript); };
      size(300, 900);
      reads(600);
      return { transcript, size, reads };
    };

    it("stays at the end when a bar above it opens before the scroll it caused is reported", () => {
      const { transcript, size } = show();
      size(180, 900);
      fireEvent.scroll(transcript);
      resized(transcript);
      expect(transcript.scrollTop).toBe(900);
    });

    it("stays at the end when a chart or table inside it grows late", () => {
      const { transcript, size } = show();
      size(300, 1300);
      resized(transcript.lastElementChild!);
      expect(transcript.scrollTop).toBe(1300);
    });

    it("never moves a reader who scrolled up, even by a little or while content grows", () => {
      for (const position of [585, 200]) {
        const { transcript, size, reads } = show();
        size(300, 960);
        reads(position);
        size(180, 1300);
        resized(transcript);
        resized(transcript.lastElementChild!);
        expect(transcript.scrollTop).toBe(position);
        cleanup();
      }
    });

    it("shows what the reader opened instead of jumping past it", async () => {
      const { transcript, size } = show();
      fireEvent.click(transcript.lastElementChild!);
      size(300, 1300);
      await act(() => new Promise(resolve => requestAnimationFrame(resolve)));
      resized(transcript.lastElementChild!);
      expect(transcript.scrollTop).toBe(600);
    });

    it("keeps following after a click that opened nothing", async () => {
      const { transcript, size } = show();
      fireEvent.click(transcript.lastElementChild!);
      await act(() => new Promise(resolve => requestAnimationFrame(resolve)));
      size(300, 1000);
      resized(transcript.lastElementChild!);
      expect(transcript.scrollTop).toBe(1000);
    });

    it("follows again once the reader returns to the end", () => {
      const { transcript, size, reads } = show();
      reads(200);
      reads(590);
      size(300, 1100);
      resized(transcript);
      expect(transcript.scrollTop).toBe(1100);
    });
  });

  it("groups a tool-assisted turn into a collapsible reasoning trace", () => {
    const withReasoning = value({
      messages: [
        entry("u1", "user", "检查模型结果"),
        entry("a1", "assistant", "我会先核对模型和诊断证据。", { stop_reason: "tool_calls" }),
        entry("t1", "tool", JSON.stringify({ ok: true, output: { result_id: "result-1" } }), { name: "inspect_model_result" }),
        entry("a2", "assistant", "模型结果已核对：系数为正。", { stop_reason: "stop" }),
      ],
    });

    render(panelWithContext(withReasoning));

    const reasoning = getByTestId("agent-reasoning-u1");
    expect(reasoning).not.toHaveAttribute("open");
    expect(reasoning.querySelector("summary")).toHaveTextContent("Read model result");
    fireEvent.click(reasoning.querySelector("summary")!);
    expect(reasoning).toHaveAttribute("open");
    expect(reasoning).toHaveTextContent("2 steps");
    expect(reasoning).toHaveTextContent("我会先核对模型和诊断证据。");
    expect(reasoning).toHaveTextContent("Read model result");
    expect(reasoning).not.toContainElement(screen.getByText("模型结果已核对：系数为正。"));
  });

  it.each(["running", "interrupted", "completed"])("keeps the latest recorded actions visible while %s and retains an older error summary", sessionStatus => {
    const openNavigation = vi.fn();
    const resultLink: AgentNavigationRef = navigationFixture("graph_node", "result-1", "Result model", "result", {
      view: "graph",
      run_id: "run-child",
      node_ref: "model:ols_1",
    });
    render(<AgentSurfaceContext.Provider value={value({
      sessionStatus, openNavigation,
      messages: [
        entry("u0", "user", "Earlier task"),
        entry("t0", "tool", JSON.stringify({ ok: false, error: "missing_column" }), { name: "inspect_data" }),
        entry("a0", "assistant", "Earlier task stopped.", { stop_reason: "stop" }),
        entry("u1", "user", "Current task"),
        entry("t1", "tool", JSON.stringify({ ok: true, output: { results: [{ label: "Difference", expression: "8 - 3", value: "5" }], raw: "LARGE_RAW_OUTPUT" } }), { name: "calculate", navigation: [resultLink] }),
        entry("t2", "tool", JSON.stringify({ ok: false, error: "artifact_unavailable" }), { name: "inspect_result" }),
        ...(sessionStatus === "completed" ? [entry("a1", "assistant", "Difference is 5; the artifact was unavailable.", { stop_reason: "stop" })] : []),
      ],
    })}><AgentPanel projectRoot="/proj" runId="run-a" compactHeader /></AgentSurfaceContext.Provider>);

    const latest = getByTestId("agent-reasoning-u1");
    expect(latest).toHaveAttribute("open");
    expect(latest).toHaveTextContent("Calculated — Difference: 8 - 3 = 5");
    expect(latest).toHaveTextContent("Read result — artifact_unavailable");
    expect(latest.querySelector("summary")).toHaveTextContent(sessionStatus === "running" ? "Working" : "Worked");
    expect(latest).not.toHaveTextContent("LARGE_RAW_OUTPUT");
    const previous = getByTestId("agent-reasoning-u0");
    expect(previous).not.toHaveAttribute("open");
    expect(previous.querySelector("summary")).toHaveTextContent(/1 step/);
    clickButton("Open result model");
    expect(openNavigation).toHaveBeenCalledWith(resultLink);
    expectNoText(/recent steps/);
  });

  it("keeps the last actual execution open after a follow-up has no recorded tools", () => {
    render(panelWithContext(value({sessionStatus: "interrupted", messages: [
      entry("u1", "user", "Fit the model."),
      entry("t1", "tool", JSON.stringify({ok: true, output: {}}), { name: "inspect_result_summary" }),
      entry("a1", "assistant", "The fit is saved; diagnostics remain.", { stop_reason: "stop" }),
      entry("u2", "user", "Continue."),
    ]})));
    expect(getByTestId("agent-reasoning-u1")).toHaveAttribute("open");
    expectVisibleText("Continue.");
  });

  it("files a draft withdrawn by the numeric check under reasoning and says why", () => {
    const withDraft = value({
      messages: [
        entry("u1", "user", "男女工资有差别吗"),
        entry("a1", "assistant", "p 值为 0.099。", { stop_reason: "revised", numeric_check: { unverified: [{ text: "0.099", closest: ["0.098491234"], kind: "number", unsourced: [], closest_omitted: 0, status: "", reason: "" }] } }),
        entry("a2", "assistant", "p 值为 0.098。", { stop_reason: "stop" }),
      ],
    });

    render(panelWithContext(withDraft));

    const reasoning = getByTestId("agent-reasoning-u1");
    expect(reasoning).toContainElement(getByTestId("agent-withdrawn-draft"));
    expectContent("agent-withdrawn-draft", "Earlier draft, withdrawn by the number check: 0.099 matched no result");
    expect(reasoning).not.toContainElement(screen.getByText("p 值为 0.098。"));
    expect(reasoning).toHaveTextContent("1 draft rewritten");
  });

  it("leaves hierarchy browsing to AI activity so the terminal owns the panel space", () => {
    const rootRef: AgentNavigationRef = navigationFixture("agent_session", "agent-main", "Agent agent_main", "context", {
      view: "agent",
      session_id: "agent-main",
    });
    const hierarchy: AgentHierarchyNode = {
      ref: rootRef,
      status: "idle",
      children: [],
    };

    render(panelWithContext(value({ hierarchy, navigationLinks: [rootRef] })));

    expect(queryByTestId("agent-context-details")).not.toBeInTheDocument();
    expectNoText("Agent context");
    expect(screen.getByRole("log", { name: /Agent transcript/ })).toBeInTheDocument();
  });

  it("offers a typed fork action on a message with a verified source node", () => {
    const forkFromMessage = vi.fn().mockResolvedValue(true);
    const openNavigation = vi.fn();
    const withMessageLink = value({ forkFromMessage, openNavigation });
    withMessageLink.messages = [entry("u1", "user", "从这个节点继续探索", { navigation: [navigationFixture("graph_node", "run-a::model:ols_1", "Source model:ols_1", "source", {
      view: "graph",
      run_id: "run-a",
      node_ref: "model:ols_1",
      forest_node_key: "run-a::model:ols_1",
    })] })];

    render(panelWithContext(withMessageLink));

    const fork = getButton("Fork from Agent message u1");
    expect(screen.getByRole("toolbar", { name: "Message actions" })).toContainElement(fork);
    expectNoText("↳ Fork Agent context");
    fireEvent.click(fork);
    expect(forkFromMessage).toHaveBeenCalledWith(
      "u1",
      expect.objectContaining({ kind: "graph_node", id: "run-a::model:ols_1" }),
    );
  });

  it("keeps a recorded tool row compact while preserving its eight references and both fork actions on disclosure", () => {
    const openNavigation = vi.fn();
    const forkConversation = vi.fn();
    const forkFromMessage = vi.fn();
    render(panelWithContext(value({ openNavigation, forkConversation, forkFromMessage, messages: [
      entry("tool-recorded", "tool", '{"ok":true}', { name: "inspect_completed_operations", navigation: recordedToolNavigation }),
    ] })));
    const tool = getByTestId("agent-message-tool");
    fireEvent.click(tool.closest(".wb-agent-reasoning")!.querySelector("summary")!);
    const summary = tool.querySelector<HTMLElement>("summary")!;
    const details = summary.closest("details");
    expect(details).not.toHaveAttribute("open");
    expect(tool).toHaveTextContent("Listed completed operations");
    expect(within(tool).getByRole("toolbar", { name: "Message actions", hidden: true })).not.toBeVisible();
    expect(tool.querySelectorAll(".wb-agent-message-link")).toHaveLength(8);
    tool.querySelectorAll(".wb-agent-message-link").forEach(link => expect(link).not.toBeVisible());

    fireEvent.click(summary);
    expect(details).toHaveAttribute("open");
    expect(within(tool).getByRole("toolbar", { name: "Message actions" })).toBeVisible();
    tool.querySelectorAll(".wb-agent-message-link").forEach(link => expect(link).toBeVisible());
    fireEvent.click(within(tool).getByRole("button", { name: "Open source model:ols_1" }));
    expect(openNavigation).toHaveBeenCalledWith(recordedToolNavigation[1]);
    fireEvent.click(within(tool).getByRole("button", { name: "Fork from here" }));
    expect(forkConversation).toHaveBeenCalledWith("tool-recorded");
    fireEvent.click(within(tool).getByRole("button", { name: "Fork from Agent message tool-recorded" }));
    expect(forkFromMessage).toHaveBeenCalledWith("tool-recorded", recordedToolNavigation[1]);
  });

  it("shows a disclosed tool toolbar without hover or focus while ordinary message actions stay quiet", () => {
    const style = document.createElement("style");
    style.textContent = readFileSync("src/workbench/agent/agent.css", "utf8");
    document.head.append(style);
    try {
      render(panelWithContext(value({ forkConversation: vi.fn(), messages: [
        entry("tool-styled", "tool", '{"ok":true}', { name: "inspect_completed_operations", navigation: recordedToolNavigation }),
        entry("answer-styled", "assistant", "The receipt is recorded.", { stop_reason: "stop", navigation: recordedToolNavigation }),
      ] })));
      const tool = getByTestId("agent-message-tool");
      fireEvent.click(tool.closest(".wb-agent-reasoning")!.querySelector("summary")!);
      const toolbar = within(tool).getByRole("toolbar", { name: "Message actions", hidden: true });
      const ordinaryToolbar = within(getByTestId("agent-message-assistant")).getByRole("toolbar", { name: "Message actions", hidden: true });
      expect(toolbar).not.toBeVisible();
      expect(getComputedStyle(ordinaryToolbar).opacity).toBe("0");

      fireEvent.click(tool.querySelector<HTMLElement>("summary")!);
      expect(toolbar.parentElement).toHaveAttribute("open");
      expect(toolbar.contains(document.activeElement)).toBe(false);
      expect(getComputedStyle(toolbar).opacity).toBe("1");
      expect(toolbar).toBeVisible();
      expect(getComputedStyle(ordinaryToolbar).opacity).toBe("0");
      const toolLinks = tool.querySelector<HTMLElement>(".wb-agent-tool-details > .wb-agent-message-links")!;
      const toolLinksStyle = getComputedStyle(toolLinks);
      expect(toolLinksStyle.display).toBe("flex");
      expect(toolLinksStyle.width).toBe("100%");
      expect(toolLinksStyle.maxWidth).toBe("100%");
      expect(toolLinksStyle.flexWrap).toBe("wrap");
      expect(["hidden", "clip"]).not.toContain(toolLinksStyle.overflowX);
      expect(toolLinks.querySelectorAll(".wb-agent-message-link")).toHaveLength(8);
      toolLinks.querySelectorAll(".wb-agent-message-link").forEach(link => expect(link).toBeVisible());
      const ordinaryLinks = getByTestId("agent-message-assistant").querySelector<HTMLElement>(":scope > .wb-agent-message-links")!;
      expect(getComputedStyle(ordinaryLinks).display).toBe("inline-flex");
    } finally {
      style.remove();
    }
  });

  it("keeps a failed receipt's public explanation visible with its controls collapsed", () => {
    render(panelWithContext(value({ messages: [
      entry("failed-tool", "tool", JSON.stringify({ ok: false, error: "RESULT_UNAVAILABLE", error_details: [{ message: "The recorded artifact is missing." }] }), { name: "inspect_model_result", navigation: recordedToolNavigation }),
    ] })));
    const tool = getByTestId("agent-message-tool");
    expect(within(tool).getByText(/The recorded artifact is missing/)).toBeVisible();
    expect(tool.querySelector<HTMLElement>("summary")!.closest("details")).not.toHaveAttribute("open");
  });

  it("keeps a tool's context fork in its message actions with the source binding", () => {
    const forkFromMessage = vi.fn();
    const source: AgentNavigationRef = navigationFixture("graph_node", "run-a::model:ols_1", "Source model:ols_1", "source", {
      view: "graph",
      run_id: "run-a",
      node_ref: "model:ols_1",
    });
    render(panelWithContext(value({ forkFromMessage, messages: [
      entry("t1", "tool", '{"ok":true}', { name: "inspect_node_context", navigation: [source] }),
    ] })));
    const tool = getByTestId("agent-message-tool");
    expect(tool).not.toHaveTextContent("Tool receipt");
    fireEvent.click(tool.querySelector<HTMLElement>("summary")!);
    const fork = within(tool).getByRole("button", { name: "Fork from Agent message t1" });
    expect(within(tool).getByRole("toolbar", { name: "Message actions" })).toContainElement(fork);
    fireEvent.click(fork);
    expect(forkFromMessage).toHaveBeenCalledWith("t1", source);
  });

  it("retains the reason a source context cannot be forked", () => {
    render(panelWithContext(value({ messages: [entry("t1", "tool", '{"ok":true}', { navigation: [{
        kind: "graph_node", id: "missing", label: "Source missing", relation: "source", available: false,
        reason: "The source node is no longer available", href: { view: "graph", run_id: "run-a" },
      }] })] })));
    fireEvent.click(getByTestId("agent-message-tool").querySelector<HTMLElement>("summary")!);
    const fork = getButton("Fork from Agent message t1");
    expect(fork).toBeDisabled();
    expect(fork).toHaveAttribute("title", "The source node is no longer available");
  });

  it("folds dense references without discarding unavailable links or their reasons", () => {
    const openNavigation = vi.fn();
    const navigation: AgentNavigationRef[] = Array.from({ length: 8 }, (_, index) => ({
      kind: "run", id: `result-${index}`, label: `Result artifact ${index}`, relation: "result",
      available: index !== 7, reason: index === 7 ? "Artifact was removed" : undefined,
      href: { view: "graph", run_id: "run-a" },
    }));
    render(panelWithContext(value({ openNavigation, messages: [
      agentMessageFixture({ entry_id: "a1", role: "assistant", content: "Results are recorded.", navigation }),
    ] })));
    const disclosure = screen.getByText("6 more references").closest("details");
    expect(disclosure).not.toHaveAttribute("open");
    fireEvent.click(screen.getByText("6 more references"));
    const last = screen.getByRole("button", { name: "Open result artifact 7", hidden: true });
    expect(last).toBeDisabled();
    expect(last).toHaveAttribute("title", "Artifact was removed");
    const link = screen.getByRole("button", { name: "Open result artifact 6", hidden: true });
    fireEvent.click(link);
    expect(openNavigation).toHaveBeenCalledWith(navigation[6]);
  });

  it("projects tool messages as typed status lines, not raw JSON dumps", () => {
    const withTool = value();
    withTool.messages = [
      entry("u1", "user", "检查节点"),
      entry("t1", "tool", JSON.stringify({
          error: null,
          ok: true,
          output: { context_version: "node-operation-context/v1", owner_run_id: "run-a" },
        }), { name: "inspect_node_context" }),
      entry("t2", "tool", JSON.stringify({
          error: null,
          ok: true,
          output: { requires_confirmation: true, proposal: { proposal_id: "p-1" } },
        }), { name: "propose_operation" }),
      entry("t3", "tool", JSON.stringify({
          output: null,
          ok: false,
          error: "tool_runtime_error",
        }), { name: "inspect_diagnostics" }),
    ];
    render(panelWithContext(withTool));

    const toolLines = screen.getAllByTestId("agent-message-tool");
    expect(toolLines[0]).toHaveTextContent("Read node context");
        expect(toolLines[0]).not.toHaveTextContent("node-operation-context/v1");
    expect(toolLines[1]).toHaveTextContent(/Waiting for your confirmation/);
    expect(toolLines[2]).toHaveTextContent("Read diagnostics");
    expect(toolLines[2]).toHaveTextContent("tool_runtime_error");
  });

  it("keeps an explicit empty state when no turn has started", () => {
    render(panelWithContext({ ...value(), messages: [] }));
    expect(getByTestId("agent-empty")).toBeEmptyDOMElement();
  });

  it("renders a pending proposal as an explicit confirmation card", () => {
    const withProposal = value();
    withProposal.proposals = [agentProposalFixture(proposalRevision())];
    render(panelWithContext(withProposal));

    expectContent("agent-action-rail", "HC1");
    expectContent("agent-proposal-proposal-1", "HC1");
    expectButton("Confirm proposal proposal-1");
  });

  it("renders object-valued model options literally instead of mistaking them for a diff", () => {
    const withProposal = value();
    withProposal.proposals = [agentProposalFixture(proposalRevision({
      proposal_id: "proposal-model-options",
      target: { run_id: "run-a", node_ref: "model:future_1" },
      changes: {
        model_options: {
          old: { nested: true },
          new: ["a legitimate future option value"],
          additional_option: true,
        },
      },
      evidence_refs: [],
      expected_effect: ["future model option patch"],
      risks: ["semantic validation remains model-owned"],
      created_at: "2026-07-18T00:00:00Z",
      fingerprint: "fp-model-options",
    }))];

    render(panelWithContext(withProposal));

    const card = getByTestId("agent-proposal-proposal-model-options");
    expect(card).toHaveTextContent(
      'model_options: {"old":{"nested":true},"new":["a legitimate future option value"],"additional_option":true}',
    );
    expect(card).not.toHaveTextContent("→");
  });

  it("renders an NL data-cast proposal as readable intent, not raw JSON", () => {
    const withProposal = value();
    withProposal.proposals = [agentProposalFixture(proposalRevision({
      proposal_id: "proposal-cast",
      operation_id: "data.columns.cast",
      target: { run_id: "run-a", node_ref: "stage:cleaned" },
      changes: {
        casts: [
          { column: "wage", target_dtype: "string" },
          { column: "education", target_dtype: "string" },
        ],
        output_format: "csv",
      },
      evidence_refs: [],
      expected_effect: ["two columns become categorical labels"],
      risks: ["downstream model rerun required"],
      created_at: "2026-07-16T00:00:00Z",
      fingerprint: "fp-cast",
    }))];
    render(panelWithContext(withProposal));

    const card = getByTestId("agent-proposal-proposal-cast");
    expect(card).toHaveTextContent("Cast wage → string, education → string");
    // The array must not leak through as JSON.
    expect(card.textContent).not.toContain("target_dtype");
    expect(card.textContent).not.toContain("[{");
  });

  it("does not duplicate project navigation links already available in AI activity", () => {
    const navigationLinks: AgentNavigationRef[] = [navigationFixture("run", "run-child", "Child run run-child", "child", {
      view: "graph",
      run_id: "run-child",
    })];
    render(panelWithContext(value({ navigationLinks, openNavigation: vi.fn() })));

    expect(queryByTestId("agent-navigation-links")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /open child run/i })).not.toBeInTheDocument();
  });

  it("offers a human-readable audit export for the operation's owning session", () => {
    const navigationLinks: AgentNavigationRef[] = [navigationFixture("operation", "oprec-1", "model.rerun · completed", "audit", {
      view: "agent",
      session_id: "agent_chain",
      operation_record_id: "oprec-1",
    })];
    render(panelWithContext(value({ navigationLinks })));

    const link = screen.getByRole("link", { name: "Agent audit" });
    expect(link).toHaveAttribute(
      "href",
      expect.stringContaining("/agent/sessions/agent_chain/audit?project_root=%2Fproj&format=html"),
    );
  });

  it("keeps message navigation keys unique when one chain has two relations", () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const duplicateChainId = "chain-message";
    const withMessageLinks = value({
      navigationLinks: [],
      messages: [entry("message-chain-links", "assistant", "已定位到链路。", { stop_reason: "stop", navigation: [
          navigationFixture("chain", duplicateChainId, `Chain ${duplicateChainId}`, "parent", {
            view: "agent",
            chain_id: duplicateChainId,
          }),
          navigationFixture("chain", duplicateChainId, `Chain ${duplicateChainId}`, "child", {
            view: "agent",
            chain_id: duplicateChainId,
          }),
        ] })],
    });

    render(panelWithContext(withMessageLinks));

    expectButton("Open parent Chain chain-message");
    expectButton("Open child Chain chain-message");
    expect(consoleError.mock.calls.flat().join(" ")).not.toContain("same key");
    consoleError.mockRestore();
  });

  it("renders message-level navigation refs as secondary terminal links", () => {
    const openNavigation = vi.fn();
    const withMessageLink = value({ openNavigation });
    withMessageLink.navigationLinks = [];
    withMessageLink.messages = [entry("a1", "assistant", "已核对源模型。", { navigation: [navigationFixture("graph_node", "run-source::model:ols_1", "Source model:ols_1", "source", {
      view: "graph",
      run_id: "run-source",
      node_ref: "model:ols_1",
      forest_node_key: "run-source::model:ols_1",
    })] })];

    render(panelWithContext(withMessageLink));

    const link = getButton(/open source model/i);
    expect(link).toBeInTheDocument();
    expect(link).toHaveClass("wb-agent-message-link");
    fireEvent.click(link);
    expect(openNavigation).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "graph_node", id: "run-source::model:ols_1" }),
    );
  });

  it("offers decline and bounded revision actions for a pending proposal", async () => {
    const declineProposal = vi.fn().mockResolvedValue(true);
    const reviseProposal = vi.fn().mockResolvedValue(true);
    const withProposal = value({ declineProposal, reviseProposal });
    withProposal.proposals = [agentProposalFixture(proposalRevision({
      evidence_refs: [],
    }))];
    render(panelWithContext(withProposal));

    await act(async () => {
      clickButton("Decline proposal proposal-1");
    });
    await waitFor(() => {
      expect(declineProposal).toHaveBeenCalledWith("proposal-1");
    });

    await act(async () => {
      clickButton("Revise proposal proposal-1");
    });
    expectDisabledButton("Confirm proposal proposal-1");
    const editor = screen.getByLabelText("Proposal changes proposal-1.covariance.new");
    await act(async () => {
      fireEvent.change(editor, {
        target: { value: "unadjusted" },
      });
      clickButton("Save revision proposal-1");
    });
    await waitFor(() => {
      expect(reviseProposal).toHaveBeenCalledWith(
        "proposal-1",
        1,
        { covariance: { old: "nonrobust", new: "unadjusted" } },
      );
    });
  });

  it("provides the single terminal composer inside the Agent panel", () => {
    const withPrompt = value({ prompt: "inspect the active head" });
    render(panelWithContext(withPrompt));

    // The Agent panel owns the single terminal-like input. There must not be
    // be a second graph composer for the same prompt state.
    expect(screen.getByRole("textbox", { name: "Ask Agent" })).toBeInTheDocument();
    expect(screen.getByRole("listbox", { name: "Agent model" })).toBeInTheDocument();
    expectTestId("agent-context-ring");
    expectContent("agent-terminal-prompt-marker", "❯");
    expect(screen.queryByRole("textbox", { name: "Agent terminal input" })).not.toBeInTheDocument();
    expect(queryByTestId("agent-terminal-input-row")).not.toBeInTheDocument();
    expect(queryByTestId("agent-terminal-input-moved-hint")).not.toBeInTheDocument();
  });

  it("renders assistant Markdown as readable terminal blocks", () => {
    const withMarkdown = value();
    withMarkdown.messages = [
      entry("a-md", "assistant", "## Findings\n\n**Stable** result", { stop_reason: "stop" }),
    ];
    render(panelWithContext(withMarkdown));

    expect(screen.getByRole("heading", { name: "Findings" })).toBeInTheDocument();
    expectText("Stable");
    expectNoText("## Findings");
    expectNoText("**Stable** result");
  });
});


describe("AgentPanel target correction", () => {
  it("keeps the generated correction visible outside collapsed reasoning and uses the ordinary composer path", () => {
    const send = vi.fn();
    const confirm = vi.fn();
    const prompt = "Keep coef:control. Draft a correction plan; do not execute a substitute.";
    const state = value({ sendPrompt: send, confirmProposal: confirm, messages: [
      entry("target-question", "user", "Analyze the control effect"),
      entry("target-error", "tool", JSON.stringify({
        ok: false, error: "ANALYSIS_TARGET_CONFLICT", output: { status: "needs_target_decision", executed: false, recovery: {
          schema: "workbench.analysis-target-recovery.v1", source_run_id: "source-a",
          requested_result_id: "coef:control", primary_result_id: "coef:treatment",
          message: "Nothing was submitted or executed.", steps: ["Review the source", "Draft options", "Continue independent steps"],
          options: [{ id: "preserve_requested_target", label: "Keep requested target; review compatible sources", prompt }],
        } },
      }), { name: "run_operation" }),
      entry("target-answer", "assistant", "Choose the target before dependent estimation.", { stop_reason: "stop" }),
    ] });
    render(<AgentSurfaceContext.Provider value={state}><AgentPanel runId="source-a" projectRoot="/tmp/recovery-project" /></AgentSurfaceContext.Provider>);
    const notice = screen.getByRole("status", { name: "Analysis target correction" });
    expect(notice.closest("details")).toBeNull();
    clickButton("Keep requested target; review compatible sources");
    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith(prompt);
    expect(confirm).not.toHaveBeenCalled();
  });
});

describe("Agent recorded usage", () => {
  const observation = (seq:number, payload:Record<string,unknown>) => ({
    schema_version:"agent.event.v1",event_id:`usage-${seq}`,session_id:"session",seq,event_type:"provider_step",
    command_id:"command",created_at:"2026-10-20T17:00:00Z",payload:{request_id:`request-${seq}`,provider_step:seq,
      model:"test-model",usage_scope:"last_reported_snapshot",usage_state:"reported",outcome:"stop",retries:0,
      elapsed_s:1.25,first_public_s:0.2,cost:null,cost_state:"pricing_unverified",...payload},
  });
  it("shows per-step timing, tokens, weighted cache usage and unverified cost", () => {
    render(panelWithContext(value({providerSteps:[
      observation(1,{usage:{prompt_tokens:80,completion_tokens:9,prompt_cache_hit_tokens:60}}),
      observation(2,{usage:{prompt_tokens:20,completion_tokens:2,prompt_cache_hit_tokens:0},outcome:"error",retries:1}),
    ]})));
    const usage=getByTestId("agent-usage");
    expect(usage).toHaveTextContent("2 provider steps");
    expect(usage).toHaveTextContent("100 input");
    expect(usage).toHaveTextContent("11 output");
    expect(usage).toHaveTextContent("60.0% cache");
    expect(usage).toHaveTextContent("1.25s");
    expect(usage).toHaveTextContent("0.20s");
    expect(usage).toHaveTextContent("error");
    expect(usage).toHaveTextContent("Cost unverified");
  });
  it("keeps missing and invalid usage unknown and preserves failed or cancelled calls", () => {
    render(panelWithContext(value({providerSteps:[
      observation(1,{usage:null,usage_state:"unavailable",outcome:"cancelled"}),
      observation(2,{usage:{prompt_tokens:-20,completion_tokens:"9",prompt_cache_hit_tokens:90}}),
    ]})));
    const usage=getByTestId("agent-usage");
    expect(usage).toHaveTextContent("Input unavailable");
    expect(usage).toHaveTextContent("Output unavailable");
    expect(usage).toHaveTextContent("Cache unavailable");
    expect(usage).toHaveTextContent("cancelled");
    expect(usage).not.toHaveTextContent("0 input");
  });
  it("does not imply an empty usage log means zero cost", () => {
    render(panelWithContext(value()));
    expect(queryByTestId("agent-usage")).not.toBeInTheDocument();
  });

  it("folds the model's thinking beside the step that followed it", () => {
    render(panelWithContext(value({messages: [
      entry("u1", "user", "Why?"),
      entry("a1", "assistant", "Because.", { stop_reason: "stop", reasoning: "Check the residuals first." }),
    ]})));
    const thinking = getByTestId("agent-thinking");
    expect(thinking).not.toHaveAttribute("open");
    expect(thinking).toHaveTextContent("Check the residuals first.");
  });
});

describe("saved reports in the conversation", () => {
  const html = "<h1>OLS report β</h1>";
  const ref = { run_id: "source-run", artifact_id: "workflow_report_example_html",
    sha256: createHash("sha256").update(html).digest("hex") };
  const panel = (refValue?: typeof ref & { interim?: true }) => {
    const message = agentMessageFixture({
      entry_id: "saved-reply", role: "assistant", content: "Report at https://example.invalid/fake",
      stop_reason: "stop", saved_report: refValue,
    });
    return <AgentSurfaceContext.Provider value={value({ messages: [message] })}>
      <AgentPanel runId="other-active-run" projectRoot="/project one" /></AgentSurfaceContext.Provider>;
  };

  it("opens the message's registered HTML after delivery and after the transcript is restored", async () => {
    const fetchReport = vi.fn(async (_url: string) => new Response(html));
    vi.stubGlobal("fetch", fetchReport);
    vi.stubGlobal("crypto", webcrypto);
    try {
      const first = render(panel());
      expect(screen.queryByRole("button", { name: "Open saved report" })).toBeNull();
      first.rerender(panel(ref));
      const open = async () => {
        clickButton("Open saved report");
        await waitFor(() => expect(screen.getByRole("dialog", { name: "Saved report" }).querySelector("iframe")).toHaveAttribute("srcdoc", html));
        expect(screen.getByRole("dialog", { name: "Saved report" }).querySelector("iframe")).toHaveAttribute("sandbox", "");
        expect(String(fetchReport.mock.lastCall?.[0])).toContain("/runs/source-run/artifacts/workflow_report_example_html?project_root=%2Fproject%20one");
      };
      await open();
      first.unmount();
      render(panel(JSON.parse(JSON.stringify(ref))));
      await open();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("names the report of an unfinished analysis as interim", () => {
    render(panel({ ...ref, interim: true }));
    expect(screen.getByRole("button", { name: "Open interim report" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open saved report" })).toBeNull();
  });

  it("withholds changed bytes and ignores incomplete or path-shaped references", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("changed")));
    vi.stubGlobal("crypto", webcrypto);
    try {
      const view = render(panel({ ...ref, run_id: ".." }));
      expect(screen.queryByRole("button", { name: "Open saved report" })).toBeNull();
      view.rerender(panel({ ...ref, sha256: "" }));
      expect(screen.queryByRole("button", { name: "Open saved report" })).toBeNull();
      view.rerender(panel(ref));
      clickButton("Open saved report");
      await screen.findByText(/no longer matches/);
      expect(screen.getByRole("dialog", { name: "Saved report" }).querySelector("iframe")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("AgentPanel — reply and verification are separate", () => {
  it("shows the reply text unchanged with its verification beneath it", () => {
    render(
      <AgentSurfaceContext.Provider value={value({ messages: [entry("a1", "assistant", "The ATT is 0.008.\n\nFINAL ANSWER: 0.008", { stop_reason: "stop", verification: { status: "unverified", verified_results: 1,
                        unverified: ["The causal quantity you asked for is not tied to a verified estimate; a regression coefficient does not stand in for it."] } })] })}>
        <AgentPanel runId="r" projectRoot="/p" />
      </AgentSurfaceContext.Provider>,
    );
    const message = getByTestId("agent-message-assistant");
    expect(message).toHaveTextContent("FINAL ANSWER: 0.008");
    expect(message).not.toHaveTextContent("Partially complete");
    expect(within(message).getByTestId("agent-verification")).toHaveAttribute("data-status", "unverified");
  });
});
