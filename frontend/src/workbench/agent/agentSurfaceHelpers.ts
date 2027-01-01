import { type PostEstimationResult } from "../../api";
import { updateActiveToolCalls, type ActiveToolCall } from "./toolActivity";
import type { AgentContextPacket, AgentEvent, AgentOperationRecord } from "./agentTypes";
import type { ForestViewModel } from "../../lineage/api/graphViewTypes";

export interface AgentProgress {
  eventCursor: number;
  providerSteps: AgentEvent[];
  lastEventType: string | null;
  activeToolCalls: ActiveToolCall[];
  liveResponseText: string;
  liveThought: string;
  preparingTool: string;
  /** The proposal each confirmed operation record came from. */
  confirmedRecords: Record<string, string>;
  /** Why the operation of a confirmed proposal did not complete, by proposal. */
  failedProposals: Record<string, string>;
}

export const emptyProgress: AgentProgress = {
  eventCursor: 0, providerSteps: [], lastEventType: null, activeToolCalls: [], liveResponseText: "", liveThought: "", preparingTool: "",
  confirmedRecords: {}, failedProposals: {},
};

function recordOutcome(progress: AgentProgress, { event_type, payload }: AgentEvent) {
  if (event_type === "proposal_confirmed" && typeof payload.operation_record_id === "string" && typeof payload.proposal_id === "string") {
    progress.confirmedRecords = { ...progress.confirmedRecords, [payload.operation_record_id]: payload.proposal_id };
  }
  const proposalId = typeof payload.record_id === "string" ? progress.confirmedRecords[payload.record_id] : undefined;
  if (!proposalId) return;
  if (event_type === "operation_failed") {
    progress.failedProposals = { ...progress.failedProposals, [proposalId]: recordedFailure(payload.error) ?? "No cause was recorded." };
  } else if (event_type === "operation_completed") {
    const { [proposalId]: _settled, ...others } = progress.failedProposals;
    progress.failedProposals = others;
  }
}

export function createAgentFeed() {
  let current = emptyProgress;
  const subscribers = new Set<() => void>();
  const publish = (next: AgentProgress) => {
    current = next;
    subscribers.forEach(notify => notify());
  };
  return {
    snapshot: () => current,
    subscribe(listener: () => void) {
      subscribers.add(listener);
      return () => { subscribers.delete(listener); };
    },
    reset: () => publish(emptyProgress),
    start: () => publish({ ...current, activeToolCalls: [], liveResponseText: "", liveThought: "", preparingTool: "" }),
    append(events: AgentEvent[], sessionId: string, preview?: {reasoning?: string; preparing?: string}) {
      const next = { ...current, liveThought: preview?.reasoning ?? "", preparingTool: preview?.preparing ?? "" };
      const unseen = events.filter(event => event.seq > current.eventCursor && (!event.session_id || event.session_id === sessionId))
        .sort((a, b) => a.seq - b.seq).filter((event, index, all) => !index || all[index - 1].seq !== event.seq);
      if (!unseen.length) {
        if (next.liveThought !== current.liveThought || next.preparingTool !== current.preparingTool) publish(next);
        return unseen;
      }
      next.activeToolCalls = updateActiveToolCalls(current.activeToolCalls, unseen);
      const steps: AgentEvent[] = [];
      for (const event of unseen) {
        next.eventCursor = event.seq;
        if (event.event_type === "provider_step") {
          steps.push(event);
          continue;
        }
        next.lastEventType = event.event_type;
        recordOutcome(next, event);
        if (event.event_type === "message_update") {
          if (typeof event.payload.delta === "string") next.liveResponseText += event.payload.delta;
        } else if (["message_start", "message_end", "aborted", "error"].includes(event.event_type)) {
          next.liveResponseText = "";
        }
      }
      if (steps.length) next.providerSteps = current.providerSteps.concat(steps);
      publish(next);
      return unseen;
    },
  };
}

/** Terminal operation-record states — reconcile polling stops here. */
export const TERMINAL_OPERATION_STATUSES = new Set([
  "completed",
  "failed",
  "stale",
  "cancelled",
  "partial",
  "interrupted",
  "blocked",
]);

export interface AgentOperationStatus {
  record_id: string;
  proposal?: { proposal_id: string; session_id: string; revision: number; fingerprint: string };
  operation_id: string;
  status: string;
  /** Why the operation did not complete, as the server recorded it. */
  failure?: string;
  target_run_id: string | null;
  /** Program output captured from a sandboxed operation (code.execute). */
  stdout: string | null;
  /** Results of declared post-estimation steps in a completed workflow.
   *
   * A confirmed workflow that reports only "completed" leaves the question
   * that prompted it unanswered, so the transcript carries the numbers it
   * produced. */
  postEstimationResults: PostEstimationResult[];
  /** What each step's calculation came to, as the server read it from the saved results. */
  calculation?: AgentOperationRecord["calculation"];
  diff_ref: Record<string, unknown> | null;
  verification: Record<string, unknown>;
  diffFocused: boolean;
}

function recordedFailure(error: unknown): string | undefined {
  if (typeof error === "string") return error || undefined;
  const message = error && typeof error === "object" ? (error as { message?: unknown }).message : undefined;
  return typeof message === "string" && message ? message : undefined;
}

export function toOperationStatus(
  record: AgentOperationRecord,
  diffFocused = false,
): AgentOperationStatus {
  const outputs = record.outputs as
    | {
        target_run_id?: unknown;
        stdout?: unknown;
        post_estimation_results?: unknown;
      }
    | undefined;
  const target = outputs && typeof outputs === "object" ? outputs.target_run_id : null;
  const stdout = outputs && typeof outputs === "object" ? outputs.stdout : null;
  const rawResults =
    outputs && typeof outputs === "object" ? outputs.post_estimation_results : null;
  const rawDiff = record.diff_ref;
  const rawVerification = record.verification;
  return {
    record_id: record.record_id,
    proposal: record.proposal_id ? {
      proposal_id: record.proposal_id,
      session_id: record.agent_session_id,
      revision: record.proposal_revision,
      fingerprint: record.proposal_fingerprint,
    } : undefined,
    operation_id: record.operation_id,
    status: record.status,
    failure: recordedFailure(record.error),
    calculation: record.calculation,
    target_run_id: typeof target === "string" ? target : null,
    stdout: typeof stdout === "string" && stdout.length > 0 ? stdout : null,
    postEstimationResults: Array.isArray(rawResults)
      ? (rawResults.filter(
          (entry) =>
            entry !== null &&
            typeof entry === "object" &&
            typeof (entry as PostEstimationResult).operation_id === "string" &&
            (entry as PostEstimationResult).result !== null &&
            typeof (entry as PostEstimationResult).result === "object",
        ) as PostEstimationResult[])
      : [],
    diff_ref: rawDiff && typeof rawDiff === "object"
      ? rawDiff as Record<string, unknown>
      : null,
    verification: rawVerification && typeof rawVerification === "object"
      ? rawVerification as Record<string, unknown>
      : {},
    diffFocused,
  };
}

export const MAX_GLOBAL_PROJECT_NODES = 120;
export const MAX_GLOBAL_PROJECT_RUNS = 200;

function fitOverview<T>(items: T[], characters: number) {
  const end = items.findIndex(item => (characters -= JSON.stringify(item).length + 1) < 0);
  return end < 0 ? items : items.slice(0, end);
}

export function boundedGlobalProjectContext(
  projectRoot: string | null,
  forest: { forest: ForestViewModel; activeRunId: string | null },
): AgentContextPacket {
  const view = forest.forest;
  const candidates = view.nodes.slice(0, MAX_GLOBAL_PROJECT_NODES).map((node) => ({
    node_key: node.nodeKey,
    kind: node.kind,
    stage: node.stage,
    title: node.title,
    summary: node.summary ?? null,
    runs: node.runs.slice(0, 12),
  }));
  const knownRuns = new Set<string>();
  for (const node of view.nodes) {
    for (const run of node.runs) {
      knownRuns.add(run);
      if (knownRuns.size > MAX_GLOBAL_PROJECT_RUNS) break;
    }
    if (knownRuns.size > MAX_GLOBAL_PROJECT_RUNS) break;
  }
  const selectedHeads = view.heads.slice(0, MAX_GLOBAL_PROJECT_RUNS);
  const headRows = selectedHeads.map((head) => ({
    run_id: head.runId,
    head_node_hash: head.headNodeHash,
    status: head.status,
    rerun_of: head.rerunOf,
    created_at: head.createdAt,
  }));
  const runIds = Array.from(knownRuns).slice(0, MAX_GLOBAL_PROJECT_RUNS);
  const nodes = projectRoot === null ? fitOverview(candidates, 12000) : candidates;
  const heads = projectRoot === null ? fitOverview(headRows, 6000) : headRows;
  const runs = projectRoot === null ? fitOverview(runIds, 4000) : runIds;
  const headFingerprint = projectRoot === null ? null : selectedHeads
    .map((head) => `${head.runId}:${head.headNodeHash ?? "none"}:${head.status ?? "unknown"}`)
    .join("|");

  return {
    packet_version: "agent-project-context/v1",
    ...(projectRoot === null ? {} : {context_fingerprint: `project:${projectRoot}:heads:${headFingerprint}:nodes:${view.nodes.length}`}),
    scope: "global_project",
    project_overview: {
      family_count: view.familyCount,
      run_count: view.familyRunCount,
      active_head_run_id: forest.activeRunId,
      heads,
      runs,
      nodes,
      truncation: {
        nodes_truncated: view.nodes.length > nodes.length,
        runs_truncated: knownRuns.size > runs.length || view.heads.length > heads.length,
        raw_datasets_included: false,
        full_artifacts_included: false,
      },
    },
    response_guardrails: {
      advisory_text_only: true,
      executable_actions_allowed: false,
      graph_mutations_allowed: false,
      file_reads_allowed: false,
      must_disclose_visibility_limits: true,
    },
  };
}

// Which conversation a node or page continues. Kept across browser restarts
// (it was per-tab sessionStorage, so closing the tab "lost" the conversation);
// a value left in sessionStorage by an older build is carried over once.
export function readConversation(key: string): string | null {
  try {
    const stored = localStorage.getItem(key);
    if (stored) return stored;
    const legacy = sessionStorage.getItem(key);
    if (legacy) {
      localStorage.setItem(key, legacy);
      sessionStorage.removeItem(key);
    }
    return legacy;
  } catch {
    return null;
  }
}

export function writeConversation(key: string, sessionId: string | null): void {
  try {
    if (sessionId) localStorage.setItem(key, sessionId);
    else localStorage.removeItem(key);
    sessionStorage.removeItem(key);
  } catch {
    // Storage can be unavailable (private windows); the conversation itself is on disk.
  }
}
