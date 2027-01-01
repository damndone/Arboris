import { describe, expect, it } from "vitest";
import { llmModelFixture, modelFields } from "../apiFixtures";
import { estimateTextTokens, startContext } from "./startContext";

const wide = llmModelFixture(modelFields("Wide", "wide", 262_144));

describe("startContext", () => {
  it("counts text the way the server does: one token per CJK character, 3.5 characters otherwise", () => {
    expect(estimateTextTokens("")).toBe(0);
    expect(estimateTextTokens("工资分析")).toBe(4);
    expect(estimateTextTokens("abcdefg")).toBe(2);
    expect(estimateTextTokens("工资 wage")).toBe(4);
  });

  it("adds the conversation and the text being written, against the model's window", () => {
    const context = startContext(wide, [{ role: "user", content: "工资" }, { role: "assistant", content: "好的" }], "继续");
    expect(context).toEqual({
      used: 14,
      remaining: 262_130,
      total: 262_144,
      assumed: false,
      breakdown: [{ label: "Conversation", tokens: 12 }, { label: "Your message", tokens: 2 }],
    });
  });

  it("follows a lower limit, and says when the window is assumed", () => {
    expect(startContext({ ...wide, context_limit_tokens: 64_000 }, [], "").total).toBe(64_000);
    const unknown = startContext(llmModelFixture(modelFields("Plain", "plain", null)), [], "");
    expect(unknown).toMatchObject({ used: 0, total: 128_000, assumed: true, breakdown: [] });
  });
});
