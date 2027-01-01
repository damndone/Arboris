import { AgentUsagePanel } from "./AgentUsagePanel";
import { recordedRefusal } from "./recordedRefusals";
import { AgentPlanPanel } from "./AgentPlanPanel";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { buildTurns, duration, messageTime } from "./transcript/turns";
import { MessageActions } from "./transcript/MessageActions";
import { useAgentProgress, useAgentSurface } from "./AgentSurfaceContext";
import { agentAuditExportUrl } from "./agentApi";
import { AgentAttachmentLink, AgentAuditLink, AgentFigurePreview, AgentSavedReport } from "./AgentFileViewer";
import { figureReference } from "../../workspace/agent/figureQuestion";
import { AgentComposer } from "./AgentComposer";
import { agentTurnActive } from "./AgentRunControls";
import type { AgentMessage, AgentNavigationRef } from "./agentTypes";
import { AgentRowsTable, shownRows } from "./AgentRowsTable";
import { EditableAgentChart } from "./EditableAgentChart";
import { chartReceipt } from "./AgentChart";
import { AgentTargetRecovery } from "./AgentTargetRecovery";
import { renderMarkdown } from "../../report/markdown";
import "./agent.css";
import { AgentOperationResult, completedProposalFor } from "./AgentOperationResult";
import { AgentApprovalBar } from "./AgentApprovalBar";
import { AgentProposalReceipt, receiptsByTurn } from "./AgentProposalReceipt";
import { activeToolActivityLabel, observableActivity, toolStep } from "./toolActivity";
import { ActivityLog, ToolStepRow } from "./transcript/ActivityLog";
import { useFollowEnd } from "./useFollowEnd";

const FIX_FAILED_STEP = {
  en: "The last analysis failed. Read its recorded cause, then propose a corrected version of only the steps that failed.",
  zh: "上一次分析失败了。请读取记录的原因，只对失败的步骤提出修正方案。",
};

function roleMarker(role: string): string {
  if (role === "user") return "❯";
  if (role === "assistant") return "·";
  return "⋮";
}

function roleLabel(role: string): string {
  if (role === "user") return "you";
  if (role === "assistant") return "agent";
  return "tool";
}

function terminalFailureMessage(
  messages: Array<{ role: string; stop_reason?: string | null; error?: string | null }>,
  transportError: string | null,
  hasPendingProposal: boolean,
): string | null {
  // A failure of the current turn takes precedence over the latest saved reply.
  const latest = [...messages].reverse().find((message) => message.role === "assistant");
  const terminal = latest?.stop_reason === "error" ? latest : undefined;
  const error = transportError ?? terminal?.error;
  if (!error) return null;
  if (error === "max_steps_exceeded" && hasPendingProposal) {
    return "The Agent reached its step limit after creating a proposal that is still awaiting your review. The proposal will not execute automatically; confirm, revise, or decline it below.";
  }
  const retained = "Completed operations and results remain recorded. Review the steps and resolve unfinished work before continuing.";
  if (error === "provider_output_limit") {
    return "The model reached its response limit before finishing. The reply is incomplete. Completed operations and results remain recorded. Review the recorded work, then request the remaining report in smaller steps.";
  }
  if (error === "agent_timeout") {
    return `The time limit was reached before the request finished. ${retained}`;
  }
  if (error === "provider_request_budget") {
    return `The next model request was not sent because the remaining turn time is shorter than a request is expected to need. ${retained}`;
  }
  if (error === "analysis_recovery_limit") {
    return "The Agent stopped after reaching its recovery limit. Completed operations and results remain recorded. Inspect the failed step and resolve its recorded cause before continuing.";
  }
  if (error === "LLMUpstreamError" || error.startsWith("LLMUpstreamError:")) {
    return `The configured provider did not return a usable response. Check the selected model in Settings. ${retained}`;
  }
  if (error === "turn_ended") {
    return "Turn ended. Completed operations and results remain recorded; nothing was rerun.";
  }
  if (error === "turn_ended_mid_step") {
    return "Turn ended. Completed operations and results remain recorded; nothing was rerun. The step that was running when it stopped may have saved results; review them before continuing.";
  }
  if (error === "tool_runtime_error") {
    return `The Agent tool runtime stopped unexpectedly. ${retained}`;
  }
  return `The Agent stopped before completing the request (${error}). ${retained}`;
}

/** A viewing shortcut must be bound by this turn's receipt, not session history. */
function stoppedOperation(receipts: AgentMessage[]): { ref: AgentNavigationRef | null; unreadable: boolean } {
  let ref: AgentNavigationRef | null = null;
  let unreadable = false;
  for (const receipt of receipts) {
    let result: { output?: { operation?: { record_id?: unknown } } };
    try {
      result = JSON.parse(receipt.content);
    } catch {
      unreadable = true;
      continue;
    }
    if (!result || typeof result !== "object" || Array.isArray(result)) {
      unreadable = true;
      continue;
    }
    const recordId = result.output?.operation?.record_id;
    if (typeof recordId !== "string" || !recordId) continue;
    const available = receipt.navigation.find(link => link.kind === "operation" && link.available && link.id === recordId && link.href.operation_record_id === recordId);
    if (available) ref = available;
  }
  return { ref, unreadable };
}

function useElapsedSeconds(startedAt: number | null | undefined, active: boolean): number | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active || startedAt == null) return undefined;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [active, startedAt]);
  return active && startedAt != null ? Math.max(0, Math.floor((now - startedAt) / 1_000)) : null;
}

/** Project a durable tool-result entry into a typed one-line status.
 *
 * Tool entries persist the full ToolResult JSON for audit/replay; the panel
 * shows what happened (tool id, ok/error, proposal-ready) instead of dumping
 * the bounded output payload into the transcript. Unparseable content falls
 * back to the raw string so nothing is silently hidden. */
export function toolStatusLine(content: string, toolName?: string | null): string {
  let payload: unknown;
  try {
    payload = JSON.parse(content);
  } catch {
    return content;
  }
  if (typeof payload !== "object" || payload === null) return content;
  const record = payload as {
    tool_id?: unknown;
    ok?: unknown;
    error?: unknown;
    error_details?: Array<{ message?: unknown }>;
    output?: {
      saved?: unknown;
      error?: unknown;
      available?: unknown;
      reason?: unknown;
      reason_code?: unknown;
      time_series_summary?: { available?: unknown; reason?: unknown; reason_code?: unknown };
      artifact_evidence?: { available?: unknown; reason?: unknown; reason_code?: unknown };
      prepared?: unknown;
      requires_confirmation?: unknown;
      proposal?: { proposal_id?: unknown };
      confirmation_reason?: unknown;
      executed?: unknown;
      inferential_tests_run_this_session?: unknown;
      operation?: { status?: unknown };
    };
  };
  const toolId =
    typeof record.tool_id === "string"
      ? record.tool_id
      : typeof toolName === "string" && toolName
        ? toolName
        : "tool";
  if (record.ok === false) {
    const explanation = recordedRefusal(record);
    if (explanation) return `${toolId} ✗ ${explanation}`;
    const error = typeof record.error === "string" ? record.error : "failed";
    const message = Array.isArray(record.error_details)
      ? record.error_details.map(detail => detail?.message).find((message): message is string => typeof message === "string" && Boolean(message.trim()))
      : undefined;
    const detail = message?.replace(/\s+/g, " ").trim().slice(0, 240);
    return `${toolId} ✗ ${error}${detail ? ` — ${detail}` : ""}`;
  }
  if (record.output?.saved === false) {
    const error = typeof record.output.error === "string" ? record.output.error.replace(/\s+/g, " ").trim().slice(0, 240) : "";
    return `${toolId} ✗ not saved${error ? ` — ${error}` : ""}`;
  }
  const unavailable = record.output?.available === false ? record.output
    : record.output?.time_series_summary?.available === false ? record.output.time_series_summary
    : record.output?.artifact_evidence?.available === false ? record.output.artifact_evidence : null;
  if (unavailable) {
    const reason = [unavailable.reason, unavailable.reason_code].find((value): value is string => typeof value === "string" && Boolean(value.trim()));
    const detail = reason?.replace(/\s+/g, " ").trim().slice(0, 240);
    return `${toolId} ✗ result unavailable${detail ? ` — ${detail}` : ""}`;
  }
  const calculations = (record.output as { results?: unknown } | undefined)?.results;
  if (toolId === "calculate" && Array.isArray(calculations)) {
    // Arithmetic done in code, so the answer can quote it (numeric check).
    const lines = calculations.map((item) => {
      const entry = item as { label?: unknown; expression?: unknown; value?: unknown; error?: unknown };
      const name = typeof entry.label === "string" && entry.label ? `${entry.label}: ` : "";
      return typeof entry.value === "string"
        ? `${name}${String(entry.expression)} = ${entry.value}`
        : `${name}${String(entry.expression)} ✗ ${String(entry.error)}`;
    });
    return `calculate ✓ ${lines.join("; ")}`;
  }
  if (record.output?.executed === true) {
    // Read-only workflows run without a click; say so, and how many tests
    // this session has run -- the count the report discloses.
    const tests = record.output.inferential_tests_run_this_session;
    const count = typeof tests === "number" ? ` · ${tests} test${tests === 1 ? "" : "s"} run this session` : "";
    const status = record.output.operation?.status;
    return status === "completed"
      ? `${toolId} ✓ read-only analysis ran without confirmation (recorded)${count}`
      : `${toolId} ✗ read-only analysis ${typeof status === "string" ? status : "failed"}`;
  }
  if (toolId === "run_operation" && record.output?.prepared === true) {
    return `${toolId} ✓ proposal prepared`;
  }
  if (record.output?.executed === false) {
    return `${toolId} ✗ read-only analysis could not run`;
  }
  if (record.output?.requires_confirmation === true) {
    const proposalId = record.output.proposal?.proposal_id;
    const ref = typeof proposalId === "string" ? ` ${proposalId}` : "";
    const reason = record.output.confirmation_reason;
    return `${toolId} ✓ proposal ready${ref} — awaiting confirmation${typeof reason === "string" ? ` (${reason})` : ""}`;
  }
  return `${toolId} ✓ ok`;
}

/** "Worked through 3 steps · rewrote the answer once" */
/** Where the earlier conversation was summarized: collapsed, with the summary inside. */
function CompactionMarker({ message }: { message: AgentMessage }) {
  const info = message.compaction;
  const trigger = info?.trigger === "manual" ? "on request" : info?.trigger === "overflow" ? "after the model refused a long request" : "near the model's context limit";
  return (
    <details className="agt-compaction" data-testid="agent-compaction" data-entry-id={message.entry_id}>
      <summary>
        <span>Earlier conversation summarized {trigger}</span>
        <span className="agt-compaction__meta">
          {info ? `${info.summarized_messages} messages · ~${info.tokens_before.toLocaleString()} tokens before` : ""}
          {" · "}{messageTime(message.at)}
        </span>
      </summary>
      {info && !info.verified && (
        <p className="agt-compaction__warn">
          Some numbers in this summary ({info.unverified_numbers.join(", ")}) did not match the conversation; the Agent will not cite them without checking again.
        </p>
      )}
      <div className="agt-compaction__body wb-agent-terminal-markdown">{renderMarkdown(message.content)}</div>
      <p className="agt-compaction__note">The Agent now reads this summary instead of the messages above it; they stay here and in the session log.</p>
    </details>
  );
}

export function workSummary(steps: number, drafts: number): string {
  const parts = [];
  if (steps > 0) parts.push(`${steps} ${steps === 1 ? "step" : "steps"}`);
  if (drafts > 0) parts.push(`${drafts} ${drafts === 1 ? "draft" : "drafts"} rewritten`);
  return parts.join(" · ");
}

export function ReplyVerification({ verification }: { verification: NonNullable<AgentMessage["verification"]> }) {
  const changed = verification.evidence_changed ? <span className="wb-agent-verification__changed">Results changed after this reply</span> : null;
  const criteria = verification.criteria_not_checked ? <span className="wb-agent-verification__note">Plan criteria not checked one by one</span> : null;
  if (verification.status === "verified") {
    const count = verification.verified_results;
    return (
      <p className="wb-agent-verification" data-testid="agent-verification" data-status="verified">
        <span aria-hidden="true">✓</span> {count > 0 ? `Verified against ${count} saved ${count === 1 ? "result" : "results"}` : "Verified"}
        {changed}
      </p>
    );
  }
  return (
    <details className="wb-agent-verification" data-testid="agent-verification" data-status="unverified">
      <summary>Not verified · {verification.unverified.length}{criteria}{changed}</summary>
      <ul>{verification.unverified.map((item) => <li key={item}>{item}</li>)}</ul>
    </details>
  );
}

const NOT_DONE_WORDS: Record<NonNullable<AgentMessage["undone_operations"]>[number]["state"], string> = {
  prepared: "prepared, not run",
  not_saved: "not saved",
  partial: "partly done",
  refused: "refused, not run",
  not_computed: "ran, no result computed",
  failed: "failed",
};

/** What the receipts say did not happen, whatever the reply says. */
export function UndoneOperations({ items }: { items: NonNullable<AgentMessage["undone_operations"]> }) {
  return (
    <details className="wb-agent-verification" data-testid="agent-undone" data-status="unverified" open>
      <summary>Not done · {items.length}</summary>
      <ul>{items.map((item, index) => <li key={index}>{item.title}: {NOT_DONE_WORDS[item.state]}{item.reason && ` — ${item.reason}`}</li>)}</ul>
    </details>
  );
}

export function withdrawnReason(message: AgentMessage): string {
  switch (message.withdrawn_by) {
    case "method_check":
      return "Earlier draft, withdrawn: its estimate came from a model not declared for this outcome, so the Agent rewrote the answer below.";
    case "convention_check":
      return "Earlier draft, withdrawn: it gave a percentage change without saying which scale it used, so the Agent rewrote the answer below.";
    case "option_check":
      return "Earlier draft, withdrawn: it never stated its chosen option in the question's words, so the Agent rewrote the answer below.";
    case "convention_field_check":
      return "Earlier draft, withdrawn: its answer used one convention where the conventions disagree, so the Agent checked the question's definition and rewrote the answer below.";
    case "period_check":
      return "Earlier draft, withdrawn: it read only the earlier period where the question named none, so the Agent chose the period and rewrote the answer below.";
    case "proportion_check":
      return "Earlier draft, withdrawn: it divided group totals or means where each unit's own proportion is averaged, so the Agent rewrote the answer below.";
    case "causal_choice_check":
      return "Earlier draft, withdrawn: its choice differed from the most supported direct edge in the causal test result, so the Agent rewrote the answer below.";
    case "plan_check":
      return "Earlier draft, withdrawn: you asked for a saved plan and it saved none, so the Agent continued below.";
    case "delivery_check":
      return "Earlier draft, withdrawn: some of the requested work was still missing, so the Agent continued below.";
    case "review":
      return "Earlier draft, withdrawn: the reviewer found problems in it, so the Agent rewrote the answer below.";
    default: {
      const numbers = withdrawnNumbers(message);
      return numbers
        ? `Earlier draft, withdrawn by the number check: ${numbers} matched no result, so the Agent rewrote the answer below.`
        : "Earlier draft, withdrawn: the Agent rewrote the answer below.";
    }
  }
}

function withdrawnNumbers(message: AgentMessage): string {
  const check = message.numeric_check;
  const unverified = check && "unverified" in check ? check.unverified : [];
  return unverified.map((item) => item.text).filter(Boolean).join(", ");
}

function navigationButtonLabel(ref: {
  kind: string;
  relation: string;
  label: string;
}): string {
  const relation = ref.relation === "source"
    ? "source"
    : ref.relation === "parent"
      ? "parent"
      : ref.relation === "child"
        ? "child"
        : ref.relation === "result"
          ? "result"
          : ref.kind;
  const label = ref.label.replace(/^(source|parent|child|result)\s+/i, "");
  return `Open ${relation} ${label}`;
}

function TurnTime({ inline = false }: { inline?: boolean }) {
  const elapsedSeconds = useElapsedSeconds(useAgentSurface().activeTurnStartedAt, true);
  return inline ? (
    <span className="agt-working__time">{elapsedSeconds === null ? "Elapsed time unavailable" : `${elapsedSeconds} s`}</span>
  ) : (
    <span data-testid="agent-turn-progress" aria-live="polite">
      {elapsedSeconds === null ? "Working · time unavailable" : `Working · ${elapsedSeconds}s`}
    </span>
  );
}

function EventCursor() {
  const agent = useAgentSurface();
  const lastEventType = useAgentProgress(agent, "lastEventType");
  const cursor = useAgentProgress(agent, "eventCursor");
  return (
    <span
      data-testid="agent-event-cursor"
      title={lastEventType ? `last event: ${lastEventType}` : "No Agent events yet"}
    >
      events #{cursor}
    </span>
  );
}

function lastRecordedAction(steps: AgentMessage[]) {
  for (let index = steps.length - 1; index >= 0; index--) {
    const message = steps[index];
    if (message.role !== "tool") continue;
    const step = toolStep(toolStatusLine(message.content, message.name), message.activity);
    const label = [step.title, step.target].filter(Boolean).join(" ");
    return { label: step.state === "failed" ? "Failed · " + label : label, state: step.state };
  }
}

function LiveReply({ follow }: { follow: () => void }) {
  const agent = useAgentSurface();
  const tools = useAgentProgress(agent, "activeToolCalls");
  const lastEventType = useAgentProgress(agent, "lastEventType");
  const text = useAgentProgress(agent, "liveResponseText");
  const thought = useAgentProgress(agent, "liveThought");
  const preparing = useAgentProgress(agent, "preparingTool");
  const activity = activeToolActivityLabel(tools) ?? (preparing ? `Preparing ${preparing}` : observableActivity(lastEventType));
  useLayoutEffect(follow, [follow, text, tools, thought, activity]);
  const currentStep = agent.plan?.steps.find(step => ["running", "in_progress"].includes(step.status));
  const progress = (
    <span
      data-testid="agent-execution-trace"
      className="agt-working"
      aria-label="Agent execution progress"
      aria-live="polite"
    >
      <span className="agt-working__dot" aria-hidden="true" />
      <span className="agt-working__label">{activity}</span>
      {currentStep && <span className="wb-agent-activity-label" title={currentStep.title}>{currentStep.title}</span>}
      <TurnTime inline />
    </span>
  );
  return (
    <div className="wb-agent-turn wb-agent-turn--live">
      {thought ? (
        <details className="wb-agent-thinking wb-agent-thinking--live">
          <summary>{progress}</summary>
          <div className="wb-agent-thinking__text" aria-label="Live thought" dir="auto">{thought}</div>
        </details>
      ) : progress}
      {text && (
        <div
          data-testid="agent-live-response"
          className="wb-agent-terminal-line"
          data-role="assistant"
          aria-label="Live Agent response"
        >
          <span className="wb-agent-terminal-marker" aria-hidden="true">{roleMarker("assistant")}</span>
          <div className="wb-agent-terminal-content wb-agent-terminal-markdown">{renderMarkdown(text)}</div>
        </div>
      )}
    </div>
  );
}

export function AgentPanel({
  runId,
  projectRoot,
  composer,
  compactHeader = false,
}: {
  runId: string;
  projectRoot: string;
  /** v1.9.0: a host may supply its own composer (the workspace Agent column). */
  composer?: ReactNode;
  /** The workspace shows the focus in its composer; it keeps only the audit link here. */
  compactHeader?: boolean;
}) {
  const agent = useAgentSurface();
  const transcriptRef = useRef<HTMLDivElement | null>(null);
  const stoppedWorkRef = useRef<HTMLDetailsElement | null>(null);
  const stoppedReplyRef = useRef<HTMLDivElement | null>(null);
  const [reviewProblem, setReviewProblem] = useState<string | null>(null);
  const turnActive = agentTurnActive(agent);
  const providerSteps = useAgentProgress(agent, "providerSteps");
  const failedProposals = useAgentProgress(agent, "failedProposals") ?? {};
  const turnError = agent.errorFromTurn ? agent.error : null;
  const terminalFailure = turnActive
    ? null
    : terminalFailureMessage(
      agent.messages,
      turnError,
      agent.proposals.some((proposal) => proposal.status === "pending"),
    );
  const auditSessionId = agent.navigationLinks.find(
    (link) => link.kind === "operation" && typeof link.href.session_id === "string",
  )?.href.session_id;
  const turns = buildTurns(agent.messages);
  const currentTurn = turns[turns.length - 1];
  const stoppedReply = currentTurn ? [...currentTurn.responses].reverse().find(message => message.stop_reason === "error") : undefined;
  const inspectCurrentTurn = Boolean(terminalFailure && (stoppedReply || turnError));
  const stoppedReceipts = inspectCurrentTurn ? currentTurn?.steps.filter(message => message.role === "tool") ?? [] : [];
  const stoppedResult = stoppedOperation(stoppedReceipts);
  const lastActivityTurn = [...turns].reverse().find(turn => turn.steps.length > 0 || turn.drafts.length > 0);
  const pendingProposals = agent.proposals.filter((proposal) => proposal.status === "pending");
  const settledProposals = agent.proposals.filter((proposal) => proposal.status !== "pending");
  const receipts = receiptsByTurn(turns, settledProposals);
  const operation = agent.activeOperation;
  const operationOwner = completedProposalFor(operation, settledProposals);
  const failureOnReceipt = operation?.proposal !== undefined && failedProposals[operation.proposal.proposal_id] !== undefined;
  const latestSettled = settledProposals[settledProposals.length - 1];
  const canAskForFix = !turnActive && pendingProposals.length === 0 && currentTurn !== undefined
    && receipts.get(currentTurn.id)?.includes(latestSettled);
  const fixLanguage = /[\u3400-\u9fff]/.test(currentTurn?.user?.content ?? "") ? "zh" : "en";
  const renderReceipts = (turnId: string) => receipts.get(turnId)?.map(proposal => (
    <AgentProposalReceipt key={proposal.proposal_id} proposal={proposal}
      operation={proposal === operationOwner ? operation : null}
      failure={failedProposals[proposal.proposal_id]}
      onFix={canAskForFix && proposal === latestSettled ? () => { void agent.sendPrompt(FIX_FAILED_STEP[fixLanguage]); } : undefined} />
  ));
  const pinned = new Set((agent.chapters ?? []).map((chapter) => chapter.entry_id));
  useEffect(() => { setReviewProblem(null); }, [agent.sessionId, currentTurn?.id, terminalFailure]);
  const follow = useFollowEnd(transcriptRef, agent.sessionId);
  const reviewStoppedContent = (kind: "steps" | "reply") => {
    const target = kind === "steps" ? stoppedWorkRef.current : stoppedReplyRef.current;
    if (!target) {
      setReviewProblem("The recorded content could not be opened in this view. Reopen the saved conversation to inspect it.");
      return;
    }
    setReviewProblem(null);
    if (kind === "steps") {
      stoppedWorkRef.current!.open = true;
      stoppedWorkRef.current!.querySelector("summary")?.focus();
    } else {
      target.focus();
    }
    target.scrollIntoView({ block: "nearest" });
  };
  const renderTranscriptMessage = (message: AgentMessage) => {
    const sourceRef = message.navigation?.find(
      (link) => link.kind === "graph_node" && link.available,
    ) ?? message.navigation?.find((link) => link.kind === "graph_node");
    const references = message.navigation?.map((link) => (
      <button
        key={`${link.kind}:${link.id}:${link.relation}`}
        type="button"
        className="wb-agent-message-link"
        aria-label={navigationButtonLabel(link)}
        disabled={!link.available || !agent.openNavigation}
        title={!link.available ? link.reason ?? "Unavailable" : !agent.openNavigation ? "Navigation is unavailable in this view" : link.label}
        onClick={() => { if (link.available) agent.openNavigation?.(link); }}
      >
        ↗ {link.label}
      </button>
    ));
    const denseReferences = message.role !== "tool" && (references?.length ?? 0) > 3;
    const messageNavigation = message.navigation && message.navigation.length > 0 && (
      <div className="wb-agent-message-links" aria-label="Message navigation links">
        {denseReferences ? references?.slice(0, 2) : references}
        {denseReferences && <details className="wb-agent-message-references">
          <summary>{references!.length - 2} more references</summary>
          <div className="wb-agent-message-links">{references?.slice(2)}</div>
        </details>}
      </div>
    );
    const messageActions = (sourceRef || (message.role !== "tool" && message.stop_reason !== "revised" && message.stop_reason !== "tool_calls")) && (
      <MessageActions
        message={message}
        pinned={pinned.has(message.entry_id)}
        busy={turnActive}
        onRewind={agent.rewindTo}
        onFork={agent.forkConversation}
        onForkContext={sourceRef ? (entryId) => { void agent.forkFromMessage?.(entryId, sourceRef); } : undefined}
        forkContextDisabledReason={sourceRef ? !sourceRef.available ? sourceRef.reason ?? "The source node is unavailable" : !agent.forkFromMessage ? "Forking is unavailable in this view" : !sourceRef.href.run_id || !sourceRef.href.node_ref ? "The source node reference is incomplete" : undefined : undefined}
        onPin={agent.pinChapter}
        onUnpin={agent.unpinChapter}
      />
    );
    const namedFigure = message.role === "user" && !message.attachments?.some((item) => item.kind === "image")
      ? figureReference(message.content) : null;
    return (
      <div
        key={message.entry_id}
        data-testid={`agent-message-${message.role}`}
        data-role={message.role}
        data-entry-id={message.entry_id}
        ref={inspectCurrentTurn && message.entry_id === stoppedReply?.entry_id ? stoppedReplyRef : undefined}
        tabIndex={inspectCurrentTurn && message.entry_id === stoppedReply?.entry_id ? -1 : undefined}
        className={`wb-agent-terminal-line${message.role === "tool" ? " wb-agent-tool-receipt" : ""}`}
      >
        <span className="wb-agent-terminal-marker" title={roleLabel(message.role)}>
          {roleMarker(message.role)}
        </span>
        {message.role === "tool" ? (
          <ToolStepRow step={toolStep(toolStatusLine(message.content, message.name), message.activity)} content={message.content}>
            {messageNavigation}
            {messageActions}
          </ToolStepRow>
        ) : message.role === "assistant" ? (
          <div className="wb-agent-terminal-content wb-agent-terminal-markdown">
            {message.reasoning?.trim() && (
              <details className="wb-agent-thinking" data-testid="agent-thinking">
                <summary>Thought</summary>
                <div className="wb-agent-thinking__text">{message.reasoning}</div>
              </details>
            )}
            {message.stop_reason === "revised" && (
              <p data-testid="agent-withdrawn-draft" className="wb-agent-withdrawn-draft">
                {withdrawnReason(message)}
              </p>
            )}
            {renderMarkdown(message.content)}
            {message.undone_operations && <UndoneOperations items={message.undone_operations} />}
            {message.verification && <ReplyVerification verification={message.verification} />}
            <AgentSavedReport message={message} projectRoot={projectRoot} />
          </div>
        ) : (
          <span className="wb-agent-terminal-content wb-agent-terminal-plain">
            {message.attachments?.length ? (
              <span className="wb-agent-attachments" data-testid="agent-message-attachments">
                {message.attachments.map((item) => (
                  <AgentAttachmentLink key={item.attachment_id} attachment={item} url={agent.attachmentUrl?.(item.attachment_id)} />
                ))}
              </span>
            ) : null}
            {namedFigure && (
              <span className="wb-agent-attachments"><AgentFigurePreview figure={namedFigure} projectRoot={projectRoot} /></span>
            )}
            {message.content}
          </span>
        )}
        {message.role !== "tool" && message.stop_reason !== "tool_calls" && <>{messageNavigation}{messageActions}</>}
      </div>
    );
  };

  return (
    <section
      data-testid="agent-panel"
      aria-label="Agent panel"
      className="wb-agent-panel"
    >
      {compactHeader && (providerSteps.length || auditSessionId) ? (
        <div className="wb-agent-meta">
          <AgentUsagePanel events={providerSteps} compact />
          {auditSessionId && (
            <AgentAuditLink url={agentAuditExportUrl(projectRoot, auditSessionId)} title="Agent audit">Audit</AgentAuditLink>
          )}
        </div>
      ) : null}
      {!compactHeader && <header className="wb-agent-panel__header">
        <strong>agent</strong>
        <span className="wb-agent-panel__scope">{agent.scopeLabel}</span>
        {turnActive && <TurnTime />}
        <EventCursor />
        {auditSessionId && (
          <AgentAuditLink url={agentAuditExportUrl(projectRoot, auditSessionId)} title="Agent audit" className="wb-agent-audit-link">Agent audit</AgentAuditLink>
        )}
      </header>}
      {!compactHeader && <AgentUsagePanel events={providerSteps} />}
      <AgentPlanPanel key={agent.sessionId ?? "new"} />
      <div
        ref={transcriptRef}
        role="log"
        aria-label={`Agent transcript for ${runId}`}
        className="wb-agent-terminal"
      >
        {agent.chapters && agent.chapters.length > 0 && (
          <nav className="agt-chapters" aria-label="Chapters">
            <span>Chapters</span>
            {agent.chapters.map((chapter) => (
              <button
                key={chapter.entry_id}
                type="button"
                title={`Pinned ${messageTime(chapter.at)}`}
                onClick={() => (transcriptRef.current?.querySelector(`[data-chart-entry="${CSS.escape(chapter.entry_id)}"]`) ?? transcriptRef.current
                  ?.querySelector(`[data-entry-id="${CSS.escape(chapter.entry_id)}"]`))
                  ?.scrollIntoView({ behavior: "smooth", block: "start" })}
              >
                {chapter.title}
              </button>
            ))}
          </nav>
        )}
        {agent.messages.length === 0 && !turnActive ? (
          <div data-testid="agent-empty" className="wb-agent-terminal-empty" />
        ) : turns.map((turn, index) => {
          const latest = index === turns.length - 1;
          const live = turnActive && latest;
          const action = lastRecordedAction(turn.steps);
          const lastReply = turn.responses[turn.responses.length - 1];
          if (turn.summary) return <CompactionMarker key={turn.id} message={turn.summary} />;
          return (
            <div key={turn.id} className="wb-agent-turn">
              {turn.user && renderTranscriptMessage(turn.user)}
              {(turn.steps.length > 0 || turn.drafts.length > 0) && (
                <details ref={latest && inspectCurrentTurn ? stoppedWorkRef : undefined} data-testid={`agent-reasoning-${turn.id}`} className="wb-agent-reasoning" open={turn === lastActivityTurn && (inspectCurrentTurn || agent.sessionStatus === "interrupted" || action?.state === "failed")}>
                  <summary>
                    <span>
                      {live ? "Working" : lastReply?.stop_reason === "error" || lastReply?.stop_reason === "aborted" ? "Stopped" : "Worked"}
                      <span className="wb-agent-work-count"> · {workSummary(turn.steps.length, turn.drafts.length)}</span>
                      {action && <span className="wb-agent-activity-label" title={action.label}>{action.label}</span>}
                    </span>
                    {turn.seconds !== null && <span>{duration(turn.seconds)}</span>}
                  </summary>
                  <div className="wb-agent-reasoning-content">
                    <ActivityLog steps={turn.steps} live={live} render={renderTranscriptMessage} />
                    {turn.drafts.map(renderTranscriptMessage)}
                  </div>
                </details>
              )}
              {turn.steps.map((message) => {
                const shown = shownRows(message);
                return shown ? <AgentRowsTable key={`rows-${message.entry_id}`} shown={shown} /> : null;
              })}
              {turn.steps.map((message) => {
                const receipt = chartReceipt(message);
                return receipt ? <EditableAgentChart key={JSON.stringify([projectRoot, agent.sessionId, message.entry_id, receipt.revision])}
                  {...receipt} projectRoot={projectRoot} sessionId={agent.sessionId ?? null} entryId={message.entry_id}
                  disabled={turnActive} pinned={pinned.has(message.entry_id)} onPin={agent.pinChapter} onUnpin={agent.unpinChapter} /> : null;
              })}
              {turn.steps.filter((message) => message.role === "tool").map((message) => (
                <AgentTargetRecovery key={`target-recovery-${message.entry_id}`} content={message.content}
                  disabled={turnActive || agent.confirmationBusyId !== null}
                  onSelect={(prompt) => { void agent.sendPrompt(prompt); }} />
              ))}
              {turn.responses.map(renderTranscriptMessage)}
              {!live && lastReply?.stop_reason === "aborted" && <small data-testid="agent-turn-stopped" className="wb-agent-stop-note">Stopped</small>}
              {renderReceipts(turn.id)}
            </div>
          );
        })}
        {renderReceipts("")}
        {operation && !operationOwner && !failureOnReceipt && <AgentOperationResult key={operation.record_id} operation={operation} />}
        {terminalFailure && (
          <div data-testid="agent-turn-error" role="status" className="wb-agent-callout">
            <span>{terminalFailure}</span>
            {inspectCurrentTurn && stoppedReceipts.length === 0 && <small className="wb-agent-stop-note">No tool receipts are recorded in this turn.</small>}
            {stoppedResult.unreadable && <small className="wb-agent-stop-note">Some receipt details could not be read. Review the recorded text before continuing.</small>}
            {(stoppedReceipts.length > 0 || (inspectCurrentTurn && stoppedReply?.content.trim())) && <div className="wb-agent-stop-actions">
              {stoppedReceipts.length > 0
                ? <button type="button" className="wb-agent-message-link" onClick={() => reviewStoppedContent("steps")}>Review recorded steps</button>
                : <button type="button" className="wb-agent-message-link" onClick={() => reviewStoppedContent("reply")}>Review stopped reply</button>}
              {stoppedResult.ref && <button type="button" className="wb-agent-message-link" disabled={!agent.openNavigation}
                title={!agent.openNavigation ? "Navigation is unavailable in this view" : stoppedResult.ref.label}
                onClick={() => {
                  setReviewProblem(agent.openNavigation?.(stoppedResult.ref!) ? null : "The recorded operation could not be opened. Review its source link in the recorded steps.");
                }}>Open recorded operation</button>}
            </div>}
            {reviewProblem && <small role="alert" className="wb-agent-stop-note">{reviewProblem}</small>}
          </div>
        )}
        {turnActive && <LiveReply follow={follow} />}
      </div>
      {pendingProposals.length > 0 && (
        <aside data-testid="agent-action-rail" aria-label="Agent actions" className="wb-agent-action-rail">
          <AgentApprovalBar proposals={pendingProposals} projectRoot={projectRoot} />
        </aside>
      )}
      {composer ?? <AgentComposer showScope={false} variant="terminal" />}
    </section>
  );
}
