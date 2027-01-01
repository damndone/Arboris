import "@testing-library/jest-dom/vitest";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AgentMessage } from "./agentTypes";
import { ReplyVerification, UndoneOperations, withdrawnReason } from "./AgentPanel";

describe("ReplyVerification", () => {
  it("states a verified reply with its saved result count", () => {
    render(<ReplyVerification verification={{ status: "verified", unverified: [], verified_results: 2 }} />);
    expect(screen.getByTestId("agent-verification")).toHaveTextContent("Verified against 2 saved results");
  });

  it("lists what is not verified without hiding it in the reply", () => {
    render(<ReplyVerification verification={{
      status: "unverified", verified_results: 0,
      unverified: ["This answer is not yet tied to a result computed from this dataset."],
    }} />);
    const line = screen.getByTestId("agent-verification");
    expect(line).toHaveAttribute("data-status", "unverified");
    expect(within(line).getByText("Not verified · 1")).toBeInTheDocument();
    expect(within(line).getByText("This answer is not yet tied to a result computed from this dataset.")).toBeInTheDocument();
  });

  it("marks evidence that changed after the reply", () => {
    render(<ReplyVerification verification={{ status: "verified", unverified: [], verified_results: 1, evidence_changed: true }} />);
    expect(screen.getByText("Results changed after this reply")).toBeInTheDocument();
  });
});

describe("UndoneOperations", () => {
  it("names each request that did not happen and why", () => {
    render(<UndoneOperations items={[
      { title: "Plan", state: "not_saved", reason: "the source is not a registered dataset" },
      { title: "Rerun with changes", state: "prepared", reason: "" },
    ]} />);
    const note = screen.getByTestId("agent-undone");
    expect(within(note).getByText("Not done · 2")).toBeInTheDocument();
    expect(note).toHaveTextContent("Plan: not saved — the source is not a registered dataset");
    expect(note).toHaveTextContent("Rerun with changes: prepared, not run");
  });
});

const draft = (extra: Partial<AgentMessage>) => ({
  entry_id: "e", role: "assistant", content: "draft", stop_reason: "revised", ...extra,
}) as AgentMessage;

describe("withdrawnReason", () => {
  it("names the check that withdrew the draft", () => {
    expect(withdrawnReason(draft({ withdrawn_by: "convention_check" }))).toContain("percentage change");
    expect(withdrawnReason(draft({ withdrawn_by: "option_check" }))).toContain("chosen option");
    expect(withdrawnReason(draft({ withdrawn_by: "method_check" }))).toContain("not declared for this outcome");
    expect(withdrawnReason(draft({ withdrawn_by: "convention_field_check" }))).toContain("conventions disagree");
    expect(withdrawnReason(draft({ withdrawn_by: "period_check" }))).toContain("only the earlier period");
    expect(withdrawnReason(draft({ withdrawn_by: "causal_choice_check" }))).toContain("most supported direct edge");
    expect(withdrawnReason(draft({ withdrawn_by: "proportion_check" }))).toContain("each unit's own proportion");
    expect(withdrawnReason(draft({ withdrawn_by: "plan_check" }))).toContain("saved none");
    expect(withdrawnReason(draft({ withdrawn_by: "delivery_check" }))).toContain("still missing");
    expect(withdrawnReason(draft({ withdrawn_by: "review" }))).toContain("reviewer found problems");
  });

  it("names no check when the draft records none", () => {
    expect(withdrawnReason(draft({}))).toBe("Earlier draft, withdrawn: the Agent rewrote the answer below.");
  });

  it("keeps the number check wording with the withdrawn numbers", () => {
    const text = withdrawnReason(draft({
      withdrawn_by: "number_check",
      numeric_check: { unverified: [{ text: "3.74" }] },
    } as Partial<AgentMessage>));
    expect(text).toContain("number check: 3.74 matched no result");
  });
});
