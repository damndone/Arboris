import { describe, expect, it } from "vitest";
import type { RunOverview } from "../runOverview";
import { mergeLedgers, timelineItems } from "./projectTimeline";

const overview = (runId: string, startedAt: string, status = "completed") =>
  ({ runId, number: 1, status, startedAt, outcome: "wage", predictors: [], mode: null, model: "OLS", observations: null, covariance: null, result: null, modelNodeKey: null }) as RunOverview;
const line = (what: string, at: string, extra = {}) =>
  ({ at, who: "User", what, status: "completed", summary: "", title: null, categories: [], run_id: null, produced_run_id: null, ...extra });

describe("the project's history in one list", () => {
  it("counts a record read through several analyses once, and keeps the copy that names its analysis", () => {
    const shared = line("agent.plan", "2026-12-23T10:00:00Z");
    const merged = mergeLedgers([{ entries: [shared] }, { entries: [{ ...shared, run_id: "a" }, line("data.recode", "2026-12-23T11:00:00Z")] }] as never);
    expect(merged.map((entry) => [entry.what, entry.run_id])).toEqual([["agent.plan", "a"], ["data.recode", null]]);
  });

  it("puts a submission and the analysis it made on one line, with who did it", () => {
    const items = timelineItems([
      line("run.submit", "2026-12-23T10:00:01Z", { produced_run_id: "a" }),
      line("operation.before_effect", "2026-12-23T10:30:00Z", { who: "Workbench (classification evidence)", run_id: "a" }),
      line("data.recode", "2026-12-23T11:00:00Z", { categories: ["data_change"], run_id: "a", status: "failed" }),
    ] as never, [overview("a", "2026-12-23T10:00:00Z"), overview("b", "2026-12-23T12:00:00Z", "failed")]);
    expect(items.map((item) => [item.title, item.who, item.failed, item.system, item.groups])).toEqual([
      ["OLS", null, true, false, ["models"]],
      ["Data: recode", "You", true, false, ["data"]],
      ["Operation: before effect", "Workbench (classification evidence)", false, true, []],
      ["OLS", "You", false, false, ["models"]],
    ]);
    expect(items[1].source?.runId).toBe("a");
  });
});
