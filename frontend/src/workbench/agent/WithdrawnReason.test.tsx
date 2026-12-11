import { describe, expect, it } from "vitest";
import type { AgentMessage } from "./agentTypes";
import { withdrawnReason } from "./AgentPanel";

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
  });

  it("keeps the number check wording with the withdrawn numbers", () => {
    const text = withdrawnReason(draft({
      withdrawn_by: "number_check",
      numeric_check: { unverified: [{ text: "3.74" }] },
    } as Partial<AgentMessage>));
    expect(text).toContain("number check: 3.74 matched no result");
  });
});
