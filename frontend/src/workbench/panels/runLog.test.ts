import { describe, expect, it } from "vitest";
import type { RunProgressEvent } from "../../api";
import { durationText, logAsText, summarizeRunLog } from "./runLog";

function event(kind: RunProgressEvent["event"], step: string | null, message: string, at: string, status: string | null = null): RunProgressEvent {
  return { event: kind, run_id: "r", sequence: 0, timestamp: `2026-12-23T23:02:${at}Z`, step, message, status };
}

describe("the run log by step", () => {
  it("joins a step's start and end, even around a nested step, and keeps what came out", () => {
    const log = summarizeRunLog([
      event("step_start", "estimation", "Fitting…", "30.000"),
      event("step_start", "diagnostics", "Checking…", "30.100"),
      event("step_complete", "diagnostics", "1 model checked", "30.110"),
      event("step_complete", "estimation", "Model fitted", "30.250"),
      event("step_complete", "export", "HTML kept", "30.300"),
      event("workflow_completed", null, "Workflow completed", "30.400", "completed"),
    ]);
    expect(log.steps.map((step) => [step.label, step.message, step.state, step.endedAt! - step.startedAt!])).toEqual([
      ["Estimation", "Model fitted", "done", 250],
      ["Diagnostics", "1 model checked", "done", 10],
      ["Export", "HTML kept", "done", 0],
    ]);
    expect(log.endedAt! - log.startedAt!).toBe(400);
    expect(log.terminal).toEqual({ status: "completed", message: "Workflow completed" });
  });

  it("shows where a run stopped, and leaves an unfinished step running", () => {
    const start = event("step_start", "estimation", "Fitting…", "30.000");
    expect(summarizeRunLog([start])).toMatchObject({ steps: [{ state: "running", endedAt: null }], endedAt: null, terminal: null });
    const stopped = summarizeRunLog([start, event("step_blocked", "estimation", "Not full rank", "30.010", "blocked")]);
    expect(stopped.steps).toMatchObject([{ state: "blocked", message: "Not full rank" }]);
  });

  it("writes durations a person reads, and the raw log as text", () => {
    expect([8.4, 1234, 185_000].map(durationText)).toEqual(["8 ms", "1.2 s", "3 min 05 s"]);
    expect(logAsText([event("step_start", "cleaning", "Cleaning data...", "30.000")])).toBe("2026-12-23T23:02:30.000Z  step_start  cleaning  Cleaning data...");
  });
});
