import {
  changeField, clickButton, expectButton, expectDisabledButton,
  expectNoText, expectText, getButton,
} from "../../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AgentPlanPanel } from "./AgentPlanPanel";
import { AgentRunControls } from "./AgentRunControls";
const state = vi.hoisted(() => ({ agent: {} as Record<string, any> }));
vi.mock("./AgentSurfaceContext", () => ({ useAgentSurfaceOptional: () => state.agent }));
const plan = () => ({ plan_id:"p1",version:3,status:"draft",question:"Compare groups",criteria:["Report uncertainty"],steps:[
  {step_id:"a",title:"Inspect",status:"done",operation_ids:["stat.describe"],depends_on:[],expected_outputs:["summary"]},
  {step_id:"b",title:"Compare",status:"pending",operation_ids:["stat.test"],depends_on:["a"],expected_outputs:[]}],approved_version:null });
beforeEach(() => { state.agent = {plan:plan(),planVersions:[{version:3,status:"draft",updated_at:"today"}],planBusy:false,planError:null,
  approvePlan:vi.fn().mockResolvedValue(undefined),savePlan:vi.fn().mockResolvedValue(undefined),refreshPlan:vi.fn().mockResolvedValue(undefined),
  executionMode:"ask",setExecutionMode:vi.fn(),isSubmitting:false,sessionStatus:"idle",prompt:"new direction",queueTurnMessage:vi.fn().mockResolvedValue(undefined),sendPrompt:vi.fn(),continueTurn:vi.fn(),durableTurns:[]}; });
it("keeps an old done label but does not count missing execution evidence as complete", () => {
  render(<AgentPlanPanel />);
  expectText(/0\/2 completed steps/);
  expectText("done");
  expectText(/execution evidence is unavailable/i);
});
it("counts completion only when every declared operation has a server receipt", () => {
  state.agent.plan = {...plan(), steps: [
    {...plan().steps[0], completed_operation_ids: ["stat.describe"]}, plan().steps[1]]};
  render(<AgentPlanPanel />);
  expectText(/1\/2 completed steps/);
  expectNoText(/execution evidence is unavailable/i);
});
it("shows partial execution coverage without completing the step", () => {
  state.agent.plan = {...plan(), steps: [
    {...plan().steps[0], status: "pending", operation_ids: ["stat.describe", "stat.test"],
      completed_operation_ids: ["stat.describe"]}, plan().steps[1]]};
  render(<AgentPlanPanel />);
  expectText(/0\/2 completed steps/);
  expectText("Recorded operations: 1/2");
});
it("counts each declared occurrence against one actual receipt", () => {
  state.agent.plan = {...plan(), steps: [
    {...plan().steps[0], operation_ids: ["data.recode", "data.recode"],
      completed_operation_ids: ["data.recode"]}, plan().steps[1]]};
  const view = render(<AgentPlanPanel />);
  expectText(/0\/2 completed steps/);
  expectText("Recorded operations: 1/2");
  state.agent.plan.steps[0].completed_operation_ids.push("data.recode");
  view.rerender(<AgentPlanPanel />);
  expectText(/1\/2 completed steps/);
  expectText("Recorded operations: 2/2");
});
it("keeps verified deliverables separate from failed or missing execution receipts", () => {
  state.agent.planVerification = {plan_id:"p1",plan_version:3,status:"partial",playbook_status:"requirements_met",
    criteria_verification:{plan_id:"p1",plan_version:3,basis_sha256:"a".repeat(64),status:"partial",
      requirements:[{id:"covariance",status:"verified",reason:"Registered alternate fit matches the approved request.",
        verified_artifacts:[{run_id:"run-a",artifact_id:"model-a"}]}],unbound_slots:[{criterion_index:0}]}};
  render(<AgentPlanPanel />);
  expectText(/0\/2 completed steps/);
  expect(screen.getByRole("region",{name:"Deliverable verification"})).toHaveTextContent("Partial completion");
  expect(screen.getByRole("region",{name:"Deliverable verification"})).toHaveTextContent("Core analysis checks met");
  expectText(/covariance · verified/);
  expectText(/Not bound: Report uncertainty/);
  expectText(/1 registered artifact/);
});
it("lists each result the person asked for by name and whether it was delivered", () => {
  state.agent.plan = {...plan(), completion: {scope:"question",playbooks:[],source:{run_id:"r",artifact_id:"a",sha256:"b".repeat(64)},
    requirements:[{id:"fit",covers:[{criterion_index:0}],delivers:["confidence_interval"],operation:{step_id:"a",operation_id:"model.genesis",spec:{}}}]}};
  state.agent.planVerification = {plan_id:"p1",plan_version:3,status:"partial",playbook_status:"requirements_met",
    criteria_verification:{plan_id:"p1",plan_version:3,basis_sha256:"a".repeat(64),status:"partial",
      requirements:[{id:"fit",status:"unverified",reason:"asked_result_missing: robustness_check",verified_artifacts:[],
        delivers:[{result:"confidence_interval",status:"delivered"},{result:"robustness_check",status:"missing"}]}],unbound_slots:[]}};
  render(<AgentPlanPanel />);
  expect(screen.getByRole("region",{name:"Fixed deliverable definitions"})).toHaveTextContent("Delivers: Confidence interval");
  const checked = screen.getByRole("region",{name:"Deliverable verification"});
  expect(checked).toHaveTextContent("Confidence interval: delivered");
  expect(checked).toHaveTextContent("Robustness check: missing");
});
it("checks deliverables only on request and reports local verification failure", () => {
  state.agent.verifyPlan = vi.fn().mockResolvedValue(undefined);
  const view = render(<AgentPlanPanel />);
  expect(state.agent.verifyPlan).not.toHaveBeenCalled();
  clickButton("Check deliverables");
  expect(state.agent.verifyPlan).toHaveBeenCalledTimes(1);
  state.agent.planVerificationError = "Registered evidence could not be read.";
  view.rerender(<AgentPlanPanel />);
  expect(screen.getByRole("alert")).toHaveTextContent("Registered evidence could not be read.");
  expect(state.agent.sendPrompt).not.toHaveBeenCalled();
});
it("shows the exact scientific specification before approving its machine meaning", () => {
  state.agent.plan = {...plan(),completion:{requirements:[{id:"alternate_covariance",
    covers:[{criterion_index:0},{step_id:"a",output_index:0}],allow_not_applicable:true,
    operation:{step_id:"fit",operation_id:"model.genesis",spec:{model_family:"panel_ols",covariance:"clustered"}}}]}};
  render(<AgentPlanPanel />);
  const definitions = screen.getByRole("region",{name:"Fixed deliverable definitions"});
  expect(definitions).toHaveTextContent("alternate_covariance · model.genesis");
  expect(definitions).toHaveTextContent("Report uncertainty");
  expect(definitions).toHaveTextContent("summary");
  expect(definitions).toHaveTextContent('"covariance": "clustered"');
  expect(definitions).toHaveTextContent("producer-verified");
  expect(state.agent.approvePlan).not.toHaveBeenCalled();
});
it("names a missing legacy plan definition rather than showing an empty requirement title", () => {
  state.agent.planVerification = {plan_id:"p1",plan_version:3,status:"partial",playbook_status:"requirements_met",
    criteria_verification:{plan_id:"p1",plan_version:3,basis_sha256:"a".repeat(64),status:"partial",
      requirements:[{id:"",status:"unverified",reason:"No machine-checkable approved deliverable definitions were saved.",verified_artifacts:[]}],
      unbound_slots:[{criterion_index:0}]}};
  render(<AgentPlanPanel />);
  expectText("Plan definitions · unverified");
  expectText(/Not bound: Report uncertainty/);
});
it("observes plan-event to DOM latency separately from browser paint", () => {
  const view = render(<AgentPlanPanel />);
  const samples: number[] = [];
  for (let index = 0; index < 20; index += 1) {
    const started = performance.now();
    state.agent.plan = { ...plan(), version: index + 4, question: `Recorded plan update ${index}` };
    view.rerender(<AgentPlanPanel />);
    expectText(`Recorded plan update ${index}`);
    samples.push(performance.now() - started);
  }
  console.info("PLAN_DOM_LATENCY_MS", JSON.stringify(samples));
  expect(Math.max(...samples)).toBeLessThanOrEqual(200);
});
it("shows server states and dependencies; approves exactly the displayed version without continuing", () => {
  render(<AgentPlanPanel />);
  expectText("Compare groups");
  expectText(/after a/);
  expectText("done");
  clickButton("Approve plan v3");
  expect(state.agent.approvePlan).toHaveBeenCalledWith(3);
  expect(state.agent.sendPrompt).not.toHaveBeenCalled();
  expect(state.agent.continueTurn).not.toHaveBeenCalled();
});
it("sends the version and editable envelope without step status", async () => {
  render(<AgentPlanPanel />);
  clickButton("Edit plan");
  fireEvent.change(screen.getByRole("textbox",{name:"Plan question"}),{target:{value:"Edited question"}});
  fireEvent.change(screen.getByRole("textbox",{name:"Step b title"}),{target:{value:"Edited title"}});
  clickButton("Save plan");
  await waitFor(() => expect(state.agent.savePlan).toHaveBeenCalledWith({version:3,question:"Edited question",criteria:["Report uncertainty"],steps:[
    {step_id:"a",title:"Inspect",operation_ids:["stat.describe"],depends_on:[],expected_outputs:["summary"]},
    {step_id:"b",title:"Edited title",operation_ids:["stat.test"],depends_on:["a"],expected_outputs:[]}]}));
});
it("retains drafts on conflict and server refresh", async () => {
  state.agent.savePlan.mockRejectedValue(Object.assign(new Error("Plan changed; reload the current plan."),{status:409}));
  const view=render(<AgentPlanPanel />);
  clickButton("Edit plan");
  fireEvent.change(screen.getByRole("textbox",{name:"Plan question"}),{target:{value:"My draft"}});
  clickButton("Save plan");
  expect(await screen.findByRole("alert")).toHaveTextContent(/reload/i);
  clickButton("Reload current plan");
  state.agent.plan={...plan(),version:4,question:"Another edit"};view.rerender(<AgentPlanPanel />);
  expect(screen.getByRole("textbox",{name:"Plan question"})).toHaveValue("My draft");
  expect(state.agent.refreshPlan).toHaveBeenCalled();
});
it("requires explicit delivery selection during an active turn", () => {
  state.agent.isSubmitting=true;render(<AgentRunControls />);
  expect(screen.getByRole("combobox",{name:"Agent execution mode"})).toBeEnabled();
  expectDisabledButton("Send active-turn message");
  fireEvent.change(screen.getByRole("combobox",{name:"Active-turn message delivery"}),{target:{value:"steer"}});
  clickButton("Send active-turn message");
  expect(state.agent.queueTurnMessage).toHaveBeenCalledWith("steer","new direction");
  expect(state.agent.sendPrompt).not.toHaveBeenCalled();
});

it("does not offer manual continuation for an idle session", () => {
  state.agent.sessionId="saved";
  render(<AgentRunControls />);
  expect(state.agent.continueTurn).not.toHaveBeenCalled();
  expect(screen.queryByRole("button",{name:"Continue Agent"})).not.toBeInTheDocument();
  expect(state.agent.approvePlan).not.toHaveBeenCalled();
});

it("discards the local editor when moving to another session", () => {
  state.agent.sessionId="session-a";
  const view=render(<AgentPlanPanel />);
  clickButton("Edit plan");
  fireEvent.change(screen.getByRole("textbox",{name:"Plan question"}),{target:{value:"A draft"}});
  state.agent.sessionId="session-b";
  state.agent.plan={...plan(),plan_id:"b",question:"B question"};
  view.rerender(<AgentPlanPanel />);
  expect(screen.queryByRole("textbox",{name:"Plan question"})).not.toBeInTheDocument();
  expectText("B question");
  expect(state.agent.savePlan).not.toHaveBeenCalled();
});
it("shows approval failures without an unhandled rejection", async () => {
  state.agent.approvePlan.mockRejectedValue(new Error("Version changed"));
  render(<AgentPlanPanel />);
  clickButton("Approve plan v3");
  expect(await screen.findByRole("alert")).toHaveTextContent("Version changed");
});

it("keeps preflight read-only and shows the exact blocked step before approval", async () => {
  state.agent.executionMode = "auto";
  state.agent.approveAndRunPlan = vi.fn();
  state.agent.readPlanPreflight = vi.fn().mockResolvedValue({
    plan_id: "p1", plan_version: 3, status: "blocked", can_approve: false,
    steps: [{ step_id: "b", status: "blocked", estimated_seconds: null,
      source: { run_id: "source-run", node_ref: "stage:cleaned", artifact_id: "cleaned_dataset", sha256: "b".repeat(64) },
      checks: [{ level: "L1", status: "blocked", code: "SOURCE_COLUMN_MISSING", message: "The source lacks column wage.",
        columns: ["wage"], parameter_fields: ["outcome"] }] }],
  });
  render(<AgentPlanPanel />);
  expect(state.agent.readPlanPreflight).not.toHaveBeenCalled();
  clickButton("Check parameters");
  expect(await screen.findByText(/The source lacks column wage/)).toBeInTheDocument();
  expectText(/source-run.*stage:cleaned.*cleaned_dataset/);
  expectText(/Fields: outcome/);
  expectDisabledButton("Approve plan v3");
  expectDisabledButton("Approve and run plan v3");
  expect(state.agent.approvePlan).not.toHaveBeenCalled();
  expect(state.agent.approveAndRunPlan).not.toHaveBeenCalled();
});

it("shows deferred inputs and discards a check after the plan revision changes", async () => {
  state.agent.readPlanPreflight = vi.fn().mockResolvedValue({
    plan_id: "p1", plan_version: 3, status: "deferred", can_approve: true,
    steps: [{ step_id: "b", status: "deferred", estimated_seconds: null,
      checks: [{ level: "L1", status: "deferred", code: "UPSTREAM_NOT_READY", message: "Requires the output of Inspect." }] }],
  });
  const view = render(<AgentPlanPanel />);
  clickButton("Check parameters");
  expect(await screen.findByText(/Requires the output of Inspect/)).toBeInTheDocument();
  expectText(/duration unknown/i);
  expect(getButton("Approve plan v3")).toBeEnabled();
  state.agent.plan = { ...plan(), version: 4 };
  view.rerender(<AgentPlanPanel />);
  expectNoText(/Requires the output of Inspect/);
});

it("offers non-local running turn recovery and explains server ownership validation", () => {
  state.agent.sessionId="saved";
  state.agent.sessionStatus="idle";
  state.agent.durableTurns=[{turn_id:"orphan",status:"running",requires_reconcile:false}];
  state.agent.resumeTurn=vi.fn().mockResolvedValue(undefined);
  render(<AgentRunControls />);
  clickButton("Resume original turn");
  expect(state.agent.resumeTurn).toHaveBeenCalledWith("orphan");
  expectText(/server verifies.*still running/i);
  expect(screen.queryByRole("button",{name:"Continue Agent"})).not.toBeInTheDocument();
});
it("hides recovery during a local submission", () => {
  state.agent.isSubmitting=true;
  state.agent.durableTurns=[{turn_id:"local",status:"running",requires_reconcile:false}];
  render(<AgentRunControls />);
  expect(screen.queryByRole("button",{name:"Resume original turn"})).not.toBeInTheDocument();
});

it("keeps edits made while an earlier draft save is pending without rebasing them", async () => {
  let finishSave!: () => void;
  state.agent.savePlan.mockReturnValue(new Promise<void>(resolve => { finishSave=resolve; }));
  const view=render(<AgentPlanPanel />);
  clickButton("Edit plan");
  fireEvent.change(screen.getByRole("textbox",{name:"Plan question"}),{target:{value:"Submitted A"}});
  clickButton("Save plan");
  state.agent.planBusy=true;view.rerender(<AgentPlanPanel />);
  fireEvent.change(screen.getByRole("textbox",{name:"Plan question"}),{target:{value:"Unsubmitted B"}});
  state.agent.plan={...plan(),version:4,question:"Submitted A"};
  state.agent.planBusy=false;
  await act(async () => { finishSave(); });
  view.rerender(<AgentPlanPanel />);
  expect(screen.getByRole("textbox",{name:"Plan question"})).toHaveValue("Unsubmitted B");
  expect(screen.getByText(/A newer plan is available/)).toHaveAttribute("role", "status");
  expectDisabledButton("Save plan");
  expect(state.agent.savePlan).toHaveBeenCalledTimes(1);
  expect(state.agent.savePlan).toHaveBeenCalledWith(expect.objectContaining({version:3,question:"Submitted A"}));
});

it("offers a single explicit Auto approve-and-run action while retaining approval only", () => {
  state.agent.executionMode="auto";
  state.agent.approveAndRunPlan=vi.fn().mockResolvedValue(undefined);
  render(<AgentPlanPanel />);
  expectButton("Approve plan v3");
  clickButton("Approve and run plan v3");
  expect(state.agent.approveAndRunPlan).toHaveBeenCalledWith(3);
  expect(state.agent.approvePlan).not.toHaveBeenCalled();
  expect(state.agent.continueTurn).not.toHaveBeenCalled();
});
it("hides approve-and-run in Ask mode and while editing a draft", () => {
  state.agent.approveAndRunPlan=vi.fn();
  const view=render(<AgentPlanPanel />);
  expect(screen.queryByRole("button",{name:/Approve and run/})).not.toBeInTheDocument();
  state.agent.executionMode="auto";view.rerender(<AgentPlanPanel />);
  clickButton("Edit plan");
  expect(screen.queryByRole("button",{name:/Approve and run/})).not.toBeInTheDocument();
});

it("names running and waiting steps on the collapsed plan and clocks only their bound confirmations", () => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date("2026-11-20T10:00:10Z"));
    const ref = { proposal_id: "prop-a", revision: 2, fingerprint: "current" };
    state.agent.plan = { ...plan(), steps: [
      { ...plan().steps[0], status: "running", proposal_ref: ref },
      { ...plan().steps[1], status: "awaiting", proposal_ref: { ...ref, revision: 1 } },
    ] };
    state.agent.proposals = [{ ...ref, confirmation: { ...ref, confirmed_at: "2026-11-20T10:00:00Z" } }];
    const { container } = render(<AgentPlanPanel />);
    const summary = container.querySelector("summary")!;
    expect(summary).toHaveTextContent("Running: Inspect");
    expect(summary).toHaveTextContent("Waiting: Compare");
    expect(screen.getAllByText("10 s since confirmation")).toHaveLength(1);
    act(() => vi.advanceTimersByTime(2000));
    expectText("12 s since confirmation");
  } finally {
    vi.useRealTimers();
  }
});

it("shows the preflight estimate for the matching pending step in the timeline", async () => {
  state.agent.readPlanPreflight = vi.fn().mockResolvedValue({
    plan_id: "p1", plan_version: 3, status: "ready", can_approve: true,
    steps: [{ step_id: "b", status: "ready", estimated_seconds: 18, checks: [] }],
  });
  const { container } = render(<AgentPlanPanel />);
  clickButton("Check parameters");
  await waitFor(() => expect(container.querySelector("li[data-status=pending]")).toHaveTextContent("Estimated run time: 18 s"));
  expect(container.querySelector("li[data-status=unverified]")).not.toHaveTextContent("18 s");
});

it("names Auto mode in the collapsed bar and what it still asks about, only while approval is pending", () => {
  const notice = "Auto mode";
  state.agent.plan = plan();
  state.agent.executionMode = "auto";
  const { container, rerender } = render(<AgentPlanPanel />);
  expect(container.querySelector("summary")).toHaveTextContent(notice);
  expect(screen.getByText(notice)).toHaveAttribute("title", expect.stringContaining("except high-risk steps"));
  state.agent.executionMode = "ask";
  rerender(<AgentPlanPanel />);
  expect(container.querySelector("summary")).not.toHaveTextContent(notice);
  state.agent.executionMode = "auto";
  state.agent.plan = { ...plan(), status: "approved", approved_version: 3 };
  rerender(<AgentPlanPanel />);
  expect(container.querySelector("summary")).not.toHaveTextContent(notice);
});

it.each(["ask", "auto"])("asks for no approval once every step of a draft was confirmed and run (%s)", mode => {
  state.agent.executionMode = mode;
  state.agent.approveAndRunPlan = vi.fn();
  const steps = plan().steps.map(step => ({ ...step, status: "done", completed_operation_ids: step.operation_ids }));
  state.agent.plan = { ...plan(), steps };
  const { container, rerender } = render(<AgentPlanPanel />);
  const summary = container.querySelector("summary");
  expect(summary).toHaveTextContent("completed · Execution: 2/2 completed steps");
  expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
  for (const open of [{ steps: [steps[0], plan().steps[1]] }, { steps: [{ ...steps[0], completed_operation_ids: [] }, steps[1]] },
    { steps, status: "needs_approval" }]) {
    state.agent.plan = { ...plan(), ...open };
    rerender(<AgentPlanPanel />);
    expect(summary).toHaveTextContent("Approve plan v3");
  }
});

it("reviews both causal outcomes and revises their contract without starting a model", async () => {
  const target = { estimand: "ATT", outcome: "wage", treatment: "training" };
  const second = { ...target, outcome: "hours" };
  const source = { run_id: "survey-2019", artifact_id: "survey.csv", sha256: "a".repeat(64) };
  const completion = { scope: "analysis", playbooks: ["did"], source, requirements: [], targets: [target, second] };
  state.agent.plan = { ...plan(), completion };
  const { container } = render(<AgentPlanPanel />);
  const summary = container.querySelector("summary");
  expect(summary).not.toHaveTextContent("ATT of training");
  expect(summary).toHaveTextContent("Approve plan v3");
  expect(screen.getByText("ATT of training on wage")).not.toBeVisible();
  fireEvent.click(screen.getByText("Plan v3"));
  expect(screen.getByText("ATT of training on wage")).toBeVisible();
  expect(screen.getByText("ATT of training on hours")).toBeVisible();
  const identity = screen.getByText("Source: survey.csv").closest("details")!;
  expect(identity.open).toBe(false);
  fireEvent.click(screen.getByText("Source: survey.csv"));
  expect(identity).toHaveTextContent("Run: survey-2019");
  expect(identity).toHaveTextContent(source.sha256);
  clickButton("Edit plan");
  changeField("Outcome 2", "wage");
  expectDisabledButton("Save plan");
  changeField("Outcome 2", "income");
  clickButton("Save plan");
  await waitFor(() => expect(state.agent.savePlan).toHaveBeenCalledWith(expect.objectContaining({
    completion: { ...completion, targets: [target, { ...second, outcome: "income" }] },
  })));
  expect(state.agent.sendPrompt).not.toHaveBeenCalled();
});

it("adds the omitted outcome to a single-target plan and saves only the plural binding", async () => {
  const single = { estimand: "ATT", outcome: "wage", treatment: "training" };
  const source = { run_id: "sample", artifact_id: "data", sha256: "b".repeat(64) };
  state.agent.plan = { ...plan(), completion: { scope: "question", playbooks: [], source, target: single } };
  render(<AgentPlanPanel />);
  clickButton("Edit plan");
  clickButton("Add target");
  expectDisabledButton("Save plan");
  changeField("Outcome 2", "hours");
  clickButton("Save plan");
  await waitFor(() => expect(state.agent.savePlan).toHaveBeenCalledWith(expect.objectContaining({
    completion: { scope: "question", playbooks: [], source, targets: [single, { ...single, outcome: "hours" }] },
  })));
});
