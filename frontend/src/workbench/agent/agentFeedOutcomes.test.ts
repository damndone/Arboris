import { expect, it } from "vitest";
import { createAgentFeed } from "./agentSurfaceHelpers";
import type { AgentEvent } from "./agentTypes";

const event = (seq: number, event_type: string, payload: Record<string, unknown>) =>
  ({ seq, event_type, payload, session_id: "s", created_at: "2026-01-01T00:00:00Z" }) as AgentEvent;

it("keeps the cause of a failed operation with the proposal that was confirmed", () => {
  const feed = createAgentFeed();
  feed.append([
    event(1, "proposal_confirmed", { operation_record_id: "r1", proposal_id: "p1" }),
    event(2, "operation_failed", { record_id: "r1", error: { type: "ValueError", message: "not enough rows" } }),
    event(3, "proposal_confirmed", { operation_record_id: "r2", proposal_id: "p2" }),
    event(4, "operation_completed", { record_id: "r2" }),
    event(5, "operation_failed", { record_id: "unknown", error: { message: "someone else's" } }),
  ], "s");
  expect(feed.snapshot().failedProposals).toEqual({ p1: "not enough rows" });
});

it("clears a failure once the same record completes, and names a missing cause", () => {
  const feed = createAgentFeed();
  feed.append([
    event(1, "proposal_confirmed", { operation_record_id: "r1", proposal_id: "p1" }),
    event(2, "operation_failed", { record_id: "r1", error: null }),
  ], "s");
  expect(feed.snapshot().failedProposals).toEqual({ p1: "No cause was recorded." });
  feed.append([event(3, "operation_completed", { record_id: "r1" })], "s");
  expect(feed.snapshot().failedProposals).toEqual({});
});
