import { useDraftActions } from "../../lineage/drafts/DraftActionsContext";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { ApiError } from "../../api";
import { useLineage } from "../../lineage/LineageContext";
import { buildAskAIContextPacket } from "../../lineage/detail/sections/askAiContextPacket";
import { resolveNodeOperationContext } from "../../lineage/api/nodeOperationContext";
import { targetLabel } from "../../lineage/runRail/runFormat";
import { focusFromWorkbench, resolveFocus } from "./focus";
import { useConversationFocus } from "./useConversationFocus";
import { fetchLlmConfig, fetchLlmProviders, updateLlmProvider } from "../../llm/llmApi";
import type { LlmConfigInfo, LlmProvider } from "../../llm/llmTypes";
import { useForest } from "../ForestContext";
import { useWorkbench } from "../WorkbenchStateProvider";
import { useAgentNavigationOptional } from "./agentNavigation";
import { approveAgentPlan, getAgentPlan, getAgentPlanPreflight, getAgentPlanVerification, patchAgentPlan, getAgentTurnState, continueAgentTurn, resumeAgentTurn, endAgentTurn, queueAgentTurnMessage, abortAgentTurn, createAgentSession, createAgentForkProposal, confirmAgentProposal, declineAgentProposal, fallbackProjectContext, getAgentEvents, getAgentCapabilities, getAgentOperationProjection, agentAttachmentUrl, getAgentSession, uploadAgentAttachment, getAgentSessionProjection, forkAgentSession, pinAgentChapter, reconcileAgentOperation, rewindAgentSession, compactAgentSession, unpinAgentChapter, reviseAgentProposal, sendAgentTurn } from "./agentApi";
import type { AgentPlan, AgentPlanPatch, AgentPlanVersion, AgentPlanVerification, AgentDurableTurn, AgentChapter, AgentSession, AgentContextPacket, AgentCapabilityCatalog, AgentHierarchyNode, AgentMessage, AgentModelSettings, AgentNavigationRef, AgentProposal, AgentRole } from "./agentTypes";
import { useProjectAgentMode } from "./useProjectAgentMode";
import { groupPendingProposals } from "./proposalGroups";
import { confirmationBinding, verifyOperation, verifyProposal } from "./proposalReview";
import { createAgentFeed, TERMINAL_OPERATION_STATUSES, type AgentOperationStatus, toOperationStatus, boundedGlobalProjectContext, readConversation, writeConversation } from "./agentSurfaceHelpers";
import { AgentSurfaceContext, type AgentSurfaceContextValue } from "./AgentSurfaceContext";

let firstFitCommentary: { projectRoot: string; sessionId: string; run: string } | null = null;

function useUnifiedPreview(projectRoot: string, requested: string | null) {
  const key = `workbench:agent-conversation-preview:${projectRoot}`;
  useEffect(() => {
    try {
      if (requested === "unified") sessionStorage.setItem(key, requested);
      if (requested === "legacy") sessionStorage.removeItem(key);
    } catch {
      return;
    }
  }, [key, requested]);
  if (requested) return requested === "unified";
  try {
    return sessionStorage.getItem(key) === "unified";
  } catch {
    return false;
  }
}

export function AgentSurfaceProvider({
  projectRoot,
  runId,
  children,
}: {
  projectRoot: string;
  runId: string;
  children: ReactNode;
}) {
  const { model: graphModel } = useLineage();
  const forest = useForest();
  const workbench = useWorkbench();
  const navigation = useAgentNavigationOptional();
  const [searchParams, setSearchParams] = useSearchParams();
  const unified = useUnifiedPreview(projectRoot, searchParams.get("agent_conversation"));
  const [loadedChain, setLoadedChain] = useState(false);
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [chapters, setChapters] = useState<AgentChapter[]>([]);
  const draftKey = `workbench:agent-draft:${projectRoot}`;
  const readPrompt = useCallback(() => {
    try {
      return sessionStorage.getItem(draftKey) ?? "";
    } catch {
      return "";
    }
  }, [draftKey]);
  const [prompt, setPromptState] = useState(readPrompt);
  const promptProject = useRef(projectRoot);
  const pendingPrompt = useRef<{ question: string } | null>(null);
  const latestPromptRef = useRef(prompt);
  latestPromptRef.current = prompt;
  const setPrompt = useCallback((value: string) => {
    setPromptState(value);
    try {
      if (value) sessionStorage.setItem(draftKey, value);
      else sessionStorage.removeItem(draftKey);
    } catch {
    }
  }, [draftKey]);
  const { executionMode, executionPolicy, setExecutionMode, setExecutionPolicy, setSessionMode } = useProjectAgentMode(projectRoot);
  const [planViewRequest, setPlanViewRequest] = useState(0);
  const showPlan = useCallback(() => setPlanViewRequest(request => request + 1), []);
  const [plan, setPlan] = useState<AgentPlan|null>(null);
  const latestPlanRef = useRef(plan);
  latestPlanRef.current = plan;
  const [planVersions, setPlanVersions] = useState<AgentPlanVersion[]>([]);
  const [planBusy, setPlanBusy] = useState(false);
  const [planError, setPlanError] = useState<string|null>(null);
  const [planVerification, setPlanVerification] = useState<AgentPlanVerification | null>(null);
  const [planVerificationBusy, setPlanVerificationBusy] = useState(false);
  const [planVerificationError, setPlanVerificationError] = useState<string | null>(null);
  const planVerificationRevision = useRef(0);
  const [durableTurns, setDurableTurns] = useState<AgentDurableTurn[]>([]);
  const [queueMessageBusy, setQueueMessageBusy] = useState(false);
  const [queueMessageNotice, setQueueMessageNotice] = useState<string|null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [conversationTitle, setConversationTitle] = useState<string | null>(null);
  useEffect(() => { setPlanViewRequest(0); }, [sessionId]);
  useEffect(() => {
    planVerificationRevision.current += 1;
    setPlanVerification(null);setPlanVerificationBusy(false);setPlanVerificationError(null);
  }, [sessionId, plan?.plan_id, plan?.version]);
  const planReadRevisionRef = useRef(0);
  const turnReadRevisionRef = useRef(0);
  const currentSessionRef = useRef(sessionId);
  const [persistedSessionStatus, setSessionStatus] = useState("idle");
  const [serverContext, setServerContext] = useState<AgentSession["context"] | null>(null);
  const [compacting, setCompacting] = useState(false);
  const [conversationVersion, setConversationVersion] = useState(0);
  const restoredSessionRef = useRef<AgentSession | null>(null);
  const [proposals, setProposals] = useState<AgentProposal[]>([]);
  const latestProposalsRef = useRef(proposals);
  latestProposalsRef.current = proposals;
  const [confirmationBusyId, setConfirmationBusyId] = useState<string | null>(null);
  const [activeOperation, setActiveOperation] = useState<AgentOperationStatus | null>(null);
  const [feed] = useState(createAgentFeed);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const sessionStatus = !isSubmitting && durableTurns.length > 0
    && durableTurns.every(turn => turn.status === "interrupted")
    ? "interrupted" : persistedSessionStatus;
  const [activeTurnStartedAt, setActiveTurnStartedAt] = useState<number | null>(null);
  const [errorState, setErrorState] = useState<{ message: string; fromTurn: boolean } | null>(null);
  const setError = useCallback((message: string | null) => {
    setErrorState(message === null ? null : { message, fromTurn: false });
  }, []);
  const setTurnError = useCallback((message: string | null) => {
    setErrorState(message === null ? null : { message, fromTurn: true });
  }, []);
  const error = errorState?.message ?? null;
  const errorFromTurn = errorState?.fromTurn ?? false;
  const [navigationLinks, setNavigationLinks] = useState<AgentNavigationRef[]>([]);
  const [hierarchy, setHierarchy] = useState<AgentHierarchyNode | null>(null);
  const [providers, setProviders] = useState<LlmProvider[]>([]);
  const [llmConfig, setLlmConfig] = useState<LlmConfigInfo | null>(null);
  const [capabilityCatalog, setCapabilityCatalog] = useState<AgentCapabilityCatalog | null>(null);
  const sessionRevision = useRef(0);
  const activeTurnControllerRef = useRef<AbortController | null>(null);
  const activeTurnSessionIdRef = useRef<string | null>(null);
  const confirmationControllerRef = useRef<AbortController | null>(null);

  const selectedKey = workbench.state.selectedKey;
  const graphNodes = Array.isArray(graphModel?.nodes) ? graphModel.nodes : [];
  const selectedNode = graphNodes.find((node) => node.nodeKey === selectedKey) ?? null;
  const activeRunForFocus = forest?.activeRunId ?? runId;
  const conversationFocus = useConversationFocus({
    projectRoot, runId: activeRunForFocus, selectedKey, view: workbench.state.view,
    declared: workbench.state.agentFocus, forest: forest?.forest ?? null,
    keepConversation: !unified && Boolean(sessionId || isSubmitting || searchParams.get("agent_session")),
  });
  const declaredFocus = conversationFocus.focus;
  const lastFocusChange = useRef<"selection" | "run">(selectedKey ? "selection" : "run");
  const previousSelection = useRef(selectedKey);
  const previousActiveRun = useRef(activeRunForFocus);
  if (previousSelection.current !== selectedKey) {
    lastFocusChange.current = "selection";
    previousSelection.current = selectedKey;
  }
  if (previousActiveRun.current !== activeRunForFocus) {
    lastFocusChange.current = "run";
    previousActiveRun.current = activeRunForFocus;
  }
  const staleSelectionRunId = lastFocusChange.current === "run"
    && selectedNode !== null
    && forest
    && !forest.forest.nodes.find((node) => node.nodeKey === selectedKey)?.runs.includes(activeRunForFocus)
    ? activeRunForFocus
    : null;
  const drafts = useDraftActions()?.registry;
  const shellDraftId = runId.startsWith("draft:") ? runId.slice(6) : null;
  const draftId = selectedNode?.isDraft ? selectedNode.draftId
    : !selectedKey && drafts?.size === 1 ? shellDraftId : null;
  const draftEntry = shellDraftId && draftId && !declaredFocus && !searchParams.get("agent_session")
    ? drafts?.get(draftId) : null;
  const genesisDraft = draftEntry?.draftHash && !draftEntry.sourceNodeHash ? draftEntry : null;
  const resolvedFocus = useMemo(
    () => resolveFocus(
      genesisDraft ? { kind: "project", id: projectRoot } : focusFromWorkbench({ projectRoot, declared: declaredFocus, selectedKey, staleSelectionRunId }),
      { projectRoot, activeRunId: activeRunForFocus, forest: forest?.forest ?? null },
    ),
    [activeRunForFocus, declaredFocus, forest, genesisDraft, projectRoot, selectedKey, staleSelectionRunId],
  );
  const scopeRunId = resolvedFocus.runId || runId;
  const scopedForestNodeKey = resolvedFocus.nodeKey;
  const scopedSelectedNode = scopedForestNodeKey && forest
    ? forest.forest.nodes.find((node) => node.nodeKey === scopedForestNodeKey) ?? selectedNode
    : selectedNode;
  const isGlobalScope = unified ? !loadedChain : resolvedFocus.role === "main";
  const contextPacket = useMemo<AgentContextPacket>(() => {
    if (isGlobalScope && forest) {
      const packet = boundedGlobalProjectContext(unified ? null : projectRoot, {
        forest: forest.forest, activeRunId: genesisDraft ? null : unified ? scopeRunId : forest.activeRunId,
      });
      if (genesisDraft) return { ...packet, genesis_draft: { draft_id: genesisDraft.draftId, draft_hash: genesisDraft.draftHash },
        ...(unified ? {} : {context_fingerprint: `${packet.context_fingerprint}:draft:${genesisDraft.draftId}:${genesisDraft.draftHash}`}) };
      return packet;
    }
    if (unified && isGlobalScope) {
      return {packet_version: "agent-project-context/v1", scope: "global_project",
        project_overview: {active_head_run_id: scopeRunId || null, runs: scopeRunId ? [scopeRunId] : []}};
    }
    if (forest && scopedForestNodeKey) {
      const resolved = resolveNodeOperationContext({
        forest: forest.forest,
        selected_forest_node_key: scopedForestNodeKey,
        active_head_run_id: scopeRunId,
      });
      if (resolved.ok) return buildAskAIContextPacket(resolved.context);
    }
    return fallbackProjectContext(scopeRunId, selectedKey);
  }, [forest, genesisDraft, isGlobalScope, projectRoot, scopeRunId, scopedForestNodeKey, selectedKey, unified]);

  const contextFingerprint = typeof contextPacket.context_fingerprint === "string"
    && contextPacket.context_fingerprint
    ? contextPacket.context_fingerprint
    : `${runId}:${selectedKey ?? "none"}`;
  const baseStorageKey = isGlobalScope
    ? `workbench:agent-session:${projectRoot}:main:${encodeURIComponent(contextFingerprint)}`
    : `workbench:agent-session:${projectRoot}:${scopeRunId}:${encodeURIComponent(contextFingerprint)}`;
  const pageFocus = !unified && ["report", "plan", "dataset"].includes(resolvedFocus.focus.kind);
  const storageKey = unified ? `workbench:agent-session:${projectRoot}:unified` : pageFocus
    ? `${baseStorageKey}:focus:${resolvedFocus.focus.kind}:${encodeURIComponent(resolvedFocus.focus.id)}`
    : baseStorageKey;
  const storageKeyRef = useRef(storageKey);
  storageKeyRef.current = storageKey;
  const chosenScope = JSON.stringify([projectRoot, unified, isGlobalScope,
    isGlobalScope ? genesisDraft?.draftHash ?? null : [scopeRunId, scopedForestNodeKey ?? selectedKey],
    pageFocus ? [resolvedFocus.focus.kind, resolvedFocus.focus.id] : null]);
  const openedScope = useRef({ chosenScope, key: storageKey });
  if (openedScope.current.chosenScope !== chosenScope || !(sessionId || isSubmitting)) {
    openedScope.current = { chosenScope, key: storageKey };
  }
  const openedKey = openedScope.current.key;
  const picked = useRef<{ projectRoot: string; id: string } | null>(null);
  const requestedSession = searchParams.get("agent_session") || null;
  const pickedHere = picked.current?.projectRoot === projectRoot && picked.current.id === requestedSession;
  const linkedSessionId = pageFocus && !pickedHere ? null : requestedSession;
  const linkedOperationId = unified && !linkedSessionId ? null : searchParams.get("operation") || null;
  const linkedDiffFocused = (!unified || !!linkedSessionId) && searchParams.get("diff") === "1";
  const scopeKey = linkedSessionId
    ? `workbench:agent-linked:${projectRoot}:${linkedSessionId}`
    : openedKey;
  const sessionScope = useMemo(() => ({ scopeKey, conversationVersion, linkedOperationId, linkedDiffFocused, openedKey }),
    [scopeKey, conversationVersion, linkedOperationId, linkedDiffFocused, openedKey]);
  const savedUnder = useRef({ openedKey, storageKey });
  useEffect(() => {
    const before = savedUnder.current;
    savedUnder.current = { openedKey, storageKey };
    if (!sessionId || linkedSessionId || before.openedKey !== openedKey || before.storageKey === storageKey) return;
    writeConversation(storageKey, sessionId);
    writeConversation(before.storageKey, null);
  }, [openedKey, storageKey, sessionId, linkedSessionId]);
  const activeScopeRef = useRef<typeof sessionScope | null>(sessionScope);
  useEffect(() => () => {
    activeScopeRef.current = null;
    currentSessionRef.current = null;
    confirmationControllerRef.current?.abort();
    activeTurnControllerRef.current?.abort();
  }, []);
  const isCurrent = useCallback((scope: typeof sessionScope, id: string | null) =>
    activeScopeRef.current === scope && currentSessionRef.current === id, []);
  const ownsSession = useCallback(() => isCurrent(sessionScope, sessionId), [isCurrent, sessionScope, sessionId]);
  const historyRevision = useRef(0);
  const navigationRevision = useRef(0);
  const refreshPending = useRef(false);
  const [projectionRevision, setProjectionRevision] = useState(0);
  const optimisticMessageCounterRef = useRef(0);
  const activeEventCommandRef = useRef<{ commandId: string | null; startedAt: number | null } | null>(null);
  const presentSession = useCallback((session: AgentSession, status = session.status ?? "idle") => {
    if (session.session_id !== currentSessionRef.current) throw new Error("The response belongs to a different conversation.");
    refreshPending.current = false;
    setMessages(session.messages);
    setServerContext(session.context ?? null);
    setChapters(session.chapters ?? []);
    const proposals = session.proposals ?? [];
    const owned = proposals.filter(item => item.session_id === session.session_id);
    if (owned.length !== proposals.length) setError("A proposal belongs to a different conversation. Reopen its original conversation to review it.");
    setProposals(owned);
    setConversationTitle(session.conversation_title ?? null);
    setSessionStatus(status);
  }, [setError]);
  const reloadForestRef = useRef(forest?.refetch);
  reloadForestRef.current = forest?.refetch;
  const shownOperationsRef = useRef<Set<string>>(new Set());
  const refreshNavigation = useCallback(async (
    activeSessionId: string,
    scope: typeof sessionScope,
    opening = false,
  ) => {
    const revision = ++navigationRevision.current;
    try {
      const result = await getAgentSessionProjection(projectRoot, activeSessionId);
      if (!isCurrent(scope, activeSessionId) || revision !== navigationRevision.current) return;
      const links = result?.projection?.links;
      if (Array.isArray(links)) {
        setNavigationLinks(links);
        const states = links.filter(link => link.kind === "operation").map(link => `${link.id} ${link.label}`);
        const changed = states.some(state => !shownOperationsRef.current.has(state));
        shownOperationsRef.current = new Set(states);
        if (changed && !opening) reloadForestRef.current?.();
      }
      setHierarchy(result?.projection?.hierarchy ?? null);
    } catch {
    }
  }, [projectRoot, isCurrent]);
  useEffect(() => {
    let cancelled = false;
    activeTurnControllerRef.current?.abort();
    activeTurnControllerRef.current = null;
    activeTurnSessionIdRef.current = null;
    confirmationControllerRef.current?.abort();
    confirmationControllerRef.current = null;
    activeScopeRef.current = sessionScope;
    if (promptProject.current !== projectRoot) {
      promptProject.current = projectRoot;
      setPromptState(readPrompt());
    } else if (pendingPrompt.current && !latestPromptRef.current) {
      setPrompt(pendingPrompt.current.question);
    }
    pendingPrompt.current = null;
    optimisticMessageCounterRef.current = 0;
    currentSessionRef.current = null;
    planReadRevisionRef.current += 1;turnReadRevisionRef.current += 1;
    setSessionId(null);
    setConversationTitle(null);
    setLoadedChain(false);
    setSessionMode("ask");latestPlanRef.current=null;setPlan(null);setPlanVersions([]);setPlanError(null);setPlanBusy(false);
    setPlanVerification(null);setPlanVerificationBusy(false);setPlanVerificationError(null);
    setDurableTurns([]);setQueueMessageNotice(null);setQueueMessageBusy(false);
    setMessages([]);
    setServerContext(null);
    setChapters([]);
    setProposals([]);
    setSessionStatus("idle");
    setError(null);
    setNavigationLinks([]);
    shownOperationsRef.current = new Set();
    setHierarchy(null);
    setActiveOperation(null);
    setIsSubmitting(false);
    setActiveTurnStartedAt(null);
    activeEventCommandRef.current = null;
    setConfirmationBusyId(null);
    feed.reset();
    refreshPending.current = false;
    historyRevision.current++;
    setCompacting(false);
    const restored = restoredSessionRef.current;
    const stored = restored?.session_id ?? linkedSessionId ?? readConversation(storageKeyRef.current);
    if (restored && !linkedSessionId) writeConversation(storageKeyRef.current, restored.session_id);
    if (!stored) return () => { cancelled = true; };
    const loading = restored ? Promise.resolve(restored) : getAgentSession(projectRoot, stored);
    loading.then(async (session) => {
        if (cancelled) return;
        if (session.session_id !== stored) throw new Error("The session does not match this conversation.");
        if (restoredSessionRef.current === restored) restoredSessionRef.current = null;
        currentSessionRef.current = session.session_id;
        setSessionId(session.session_id);
        setLoadedChain(session.role === "chain");
        presentSession(session);
        setSessionMode(session.execution_mode ?? "ask");
        await refreshNavigation(session.session_id, sessionScope, true);
        if (linkedOperationId) {
          try {
            const operation = await getAgentOperationProjection(
              projectRoot,
              session.session_id,
              linkedOperationId,
            );
            if (!cancelled && activeScopeRef.current === sessionScope) {
              setActiveOperation(toOperationStatus(operation.operation, linkedDiffFocused));
            }
          } catch {
          }
        }
      })
    .catch((reason: unknown) => {
        if (cancelled) return;
        if ((reason as Partial<ApiError> | null)?.status === 404) {
          if (!linkedSessionId) writeConversation(storageKeyRef.current, null);
          return;
        }
        setError("The conversation could not be loaded. It is still saved; reload to try again.");
      });
    return () => { cancelled = true; };
  }, [conversationVersion, linkedDiffFocused, linkedOperationId, linkedSessionId, projectRoot, refreshNavigation, presentSession, setSessionMode, feed, sessionScope, readPrompt, setPrompt]);

  useEffect(() => {
    if (!sessionId || !isCurrent(sessionScope, sessionId)) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let awaitingIdle = false;
    const poll = async () => {
      try {
        const result = await getAgentEvents(projectRoot, sessionId, feed.snapshot().eventCursor);
        if (cancelled || !isCurrent(sessionScope, sessionId)) return;
        const events = feed.append(result.events ?? [], sessionId, result.preview);
        for (const event of events) {
          if (event.event_type === "agent_end") awaitingIdle = true;
          if (event.event_type === "agent_start") awaitingIdle = false;
          if (event.event_type !== "turn_start") continue;
          const commandId = event.command_id ?? null;
          if (activeEventCommandRef.current?.commandId !== commandId) {
            const start = Date.parse(event.created_at);
            activeEventCommandRef.current = { commandId, startedAt: Number.isFinite(start) ? start : null };
          }
          setActiveTurnStartedAt(activeEventCommandRef.current.startedAt);
        }
        if (events.some(event => !["message_start", "message_progress", "message_update", "provider_step"].includes(event.event_type))) {
          refreshPending.current = true;
          setProjectionRevision(rev => rev + 1);
        }
        if (refreshPending.current || awaitingIdle) {
          const version = sessionRevision.current;
          const result = await getAgentSession(projectRoot, sessionId);
          if (!cancelled && isCurrent(sessionScope, sessionId) && result.session_id === sessionId
              && version === sessionRevision.current) {
            presentSession(result);
            awaitingIdle &&= ["running", "working", "cancelling"].includes(result.status ?? "idle");
          }
        }
      } catch {
      }
      if (!cancelled) timer = setTimeout(poll, 500);
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [feed, isCurrent, presentSession, sessionId, sessionScope, projectRoot]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([fetchLlmProviders(), fetchLlmConfig()])
      .then(([providerResult, config]) => {
        if (cancelled) return;
        setProviders(Array.isArray(providerResult?.providers) ? providerResult.providers : []);
        setLlmConfig(config && typeof config === "object" ? config : null);
      })
      .catch(() => {
        if (!cancelled) setLlmConfig(null);
      });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    getAgentCapabilities(projectRoot)
      .then((catalog) => {
        if (!cancelled) setCapabilityCatalog(catalog);
      })
      .catch(() => {
        if (!cancelled) setCapabilityCatalog(null);
      });
    return () => { cancelled = true; };
  }, [projectRoot]);

  const activeProvider = providers.find((provider) => provider.id === llmConfig?.provider_id);
  const modelOptions = useMemo(() => {
    const options = Array.isArray(activeProvider?.models)
      ? activeProvider.models.map((model) => ({ ...model }))
      : [];
    if (options.length > 0) return options;
    return llmConfig?.model
      ? [{
          display_name: llmConfig.model,
          request_model: llmConfig.model,
          context_window_tokens: llmConfig.context_window_tokens,
          supports_1m: llmConfig.supports_1m,
          supports_vision: llmConfig.supports_vision,
          reasoning_efforts: [],
          reasoning_effort: null,
          context_limit_tokens: null,
        }]
      : [];
  }, [activeProvider, llmConfig?.model]);
  const model = llmConfig?.model ?? modelOptions[0]?.request_model ?? "Not configured";
  const contextUsedTokens = useMemo(
    () => Math.max(
      1,
      serverContext
        ? serverContext.estimated_tokens + Math.ceil(prompt.length / 4)
        : Math.ceil(JSON.stringify(contextPacket).length / 4)
          + messages.reduce((sum, item) => sum + Math.ceil(item.content.length / 4), 0)
          + Math.ceil(prompt.length / 4),
    ),
    [contextPacket, messages, prompt, serverContext],
  );
  const activeModelRecord = modelOptions.find((option) => option.request_model === model);
  const ONE_MILLION = 1_000_000;
  const modelWindow = activeModelRecord?.context_window_tokens ?? (activeModelRecord?.supports_1m ? ONE_MILLION : null);
  const limit = activeModelRecord?.context_limit_tokens ?? null;
  const declaredWindow =
    (modelWindow !== null && limit !== null ? Math.min(modelWindow, limit) : modelWindow ?? limit)
    ?? llmConfig?.context_window_tokens
    ?? (llmConfig?.supports_1m ? ONE_MILLION : null)
    ?? (serverContext?.window_declared ? serverContext.window_tokens : null);
  const contextWindowAssumed = declaredWindow === null && Boolean(serverContext);
  const contextWindowTokens = declaredWindow ?? serverContext?.window_tokens ?? null;
  const contextPercent = contextWindowTokens
    ? Math.min(100, (contextUsedTokens / contextWindowTokens) * 100)
    : null;
  const linkedTarget = linkedSessionId ? proposals[proposals.length - 1]?.target : null;
  const focusLabel = genesisDraft ? "Uploaded draft · awaiting first fit"
    : isGlobalScope && resolvedFocus.focus.kind === "project"
    ? `Global Agent · ${forest?.forest.familyRunCount ?? 0} runs · ${forest?.forest.familyCount ?? 0} families`
    : resolvedFocus.label;
  const scopeLabel = unified && loadedChain ? "Saved chain conversation"
    : !genesisDraft && linkedSessionId && loadedChain
    ? targetLabel(linkedTarget, forest?.forest) ?? "Linked Agent session"
    : focusLabel;

  const focusPicker = useMemo(() => {
    const { options, choose } = conversationFocus;
    if (options.length < 2 || genesisDraft || (unified && loadedChain)) return undefined;
    const focus = resolvedFocus.focus;
    const current = linkedSessionId && loadedChain ? "" : options.find(option =>
      option.focus.kind === focus.kind && option.focus.id === (resolvedFocus.nodeKey && focus.kind === "node" ? resolvedFocus.nodeKey : focus.id)
    )?.key ?? "";
    const disabled = !unified && (isSubmitting || confirmationBusyId !== null || planBusy
      || ["running", "working", "cancelling"].includes(sessionStatus));
    return { options, current, disabled, choose: (key: string) => {
      if (disabled || key === current) return;
      choose(key);
      if (linkedSessionId && !unified) {
        const params = new URLSearchParams(searchParams);
        for (const param of ["agent_session", "operation", "diff"]) params.delete(param);
        setSearchParams(params, { replace: true });
      }
    } };
  }, [conversationFocus, genesisDraft, unified, loadedChain, resolvedFocus, linkedSessionId, isSubmitting,
    confirmationBusyId, planBusy, sessionStatus, searchParams, setSearchParams]);

  const modelWrite = useRef<Promise<boolean> | null>(null);
  const enqueueModelWrite = useCallback(async (write: () => Promise<boolean>) => {
    const pending = modelWrite.current?.then(write) ?? write();
    modelWrite.current = pending;
    try {
      await pending;
    } finally {
      if (modelWrite.current === pending) modelWrite.current = null;
    }
  }, []);
  const setModel = useCallback(async (value: string) => {
    if (!activeProvider || (value === llmConfig?.model && !modelWrite.current)) return;
    return enqueueModelWrite(async () => {
      setError(null);
      try {
        const updated = await updateLlmProvider(activeProvider.id, { model: value });
        setProviders((current) => current.map((provider) => provider.id === updated.id ? updated : provider));
        setLlmConfig((current) => current ? { ...current, model: updated.model } : current);
        return true;
      } catch (requestError) {
        setError(requestError instanceof Error ? requestError.message : "Unable to update Agent model");
        return false;
      }
    });
  }, [activeProvider, llmConfig?.model, enqueueModelWrite]);

  const setModelSettings = useCallback(async (requestModel: string, patch: AgentModelSettings) => {
    if (!activeProvider) return;
    return enqueueModelWrite(async () => {
      setError(null);
      try {
        const models = (activeProvider.models ?? []).map((item) =>
          item.request_model === requestModel ? { ...item, ...patch } : item);
        const updated = await updateLlmProvider(activeProvider.id, { models });
        setProviders((current) => current.map((provider) => provider.id === updated.id ? updated : provider));
        setLlmConfig(await fetchLlmConfig());
        if (sessionId && ownsSession()) {
          const session = await getAgentSession(projectRoot, sessionId);
          if (ownsSession() && session.session_id === sessionId) setServerContext(session.context ?? null);
        }
        return true;
      } catch (requestError) {
        if (ownsSession()) setError(requestError instanceof Error ? requestError.message : "Unable to update the model settings");
        return false;
      }
    });
  }, [activeProvider, ownsSession, projectRoot, sessionId, enqueueModelWrite]);

  const latestAdmissionRef = useRef({isSubmitting, sessionStatus, durableTurns, executionMode});
  latestAdmissionRef.current = {isSubmitting, sessionStatus, durableTurns, executionMode};

  const refreshPlan = useCallback(async () => {
    if (!sessionId || !ownsSession()) return;
    const revision = ++planReadRevisionRef.current;
    try {
      const result = await getAgentPlan(projectRoot, sessionId);
      if (!ownsSession() || revision !== planReadRevisionRef.current) return;
      latestPlanRef.current=result.plan;setPlan(result.plan);setPlanVersions(result.versions);setPlanError(null);
    } catch (reason) {
      if (ownsSession() && revision === planReadRevisionRef.current) setPlanError(reason instanceof Error ? reason.message : "Could not load plan.");
    }
  }, [projectRoot,sessionId,ownsSession]);
  const readPlanPreflight = useCallback(() => {
    if (!sessionId || !ownsSession()) {
      return Promise.reject(new Error("The conversation changed. Reload the current plan."));
    }
    return getAgentPlanPreflight(projectRoot, sessionId);
  }, [projectRoot, sessionId, ownsSession]);
  const verifyPlan = useCallback(async () => {
    if (!sessionId || !latestPlanRef.current || planVerificationBusy) return;
    const revision = ++planVerificationRevision.current;
    setPlanVerification(null);setPlanVerificationError(null);setPlanVerificationBusy(true);
    try {
      const result = await getAgentPlanVerification(projectRoot, sessionId);
      if (!ownsSession() || revision !== planVerificationRevision.current) return;
      if (latestPlanRef.current?.plan_id !== result.plan_id || latestPlanRef.current.version !== result.plan_version) {
        setPlanVerificationError("The plan changed. Reload it and check the current deliverables.");
        return;
      }
      setPlanVerification(result);
    } catch (reason) {
      if (ownsSession() && revision === planVerificationRevision.current)
        setPlanVerificationError(reason instanceof Error ? reason.message : "Could not verify registered deliverables.");
    } finally {
      if (ownsSession() && revision === planVerificationRevision.current) setPlanVerificationBusy(false);
    }
  }, [projectRoot,sessionId,ownsSession,planVerificationBusy]);
  const refreshTurnState = useCallback(async () => {
    if (!sessionId || !ownsSession()) return;
    const revision = ++turnReadRevisionRef.current;
    try {
      const result = await getAgentTurnState(projectRoot,sessionId);
      if (ownsSession() && revision === turnReadRevisionRef.current) setDurableTurns(result.turns);
    } catch (reason) {
      if (ownsSession() && revision === turnReadRevisionRef.current) setError(reason instanceof Error ? reason.message : "Could not load turn recovery state.");
    }
  }, [projectRoot,sessionId,ownsSession]);
  useEffect(() => {
    void refreshPlan();
    void refreshTurnState();
  }, [refreshPlan, refreshTurnState, projectionRevision, isSubmitting]);
  const savePlan = useCallback(async (draft: AgentPlanPatch) => {
    if (!sessionId || planBusy || !ownsSession()) return;
    planReadRevisionRef.current += 1;
    setPlanBusy(true);setPlanError(null);
    try {
      const result = await patchAgentPlan(projectRoot,sessionId,draft);
      if (ownsSession()) {latestPlanRef.current=result.plan;setPlan(result.plan);await refreshPlan();}
    } finally { if (ownsSession()) setPlanBusy(false); }
  }, [projectRoot,sessionId,ownsSession,planBusy,refreshPlan]);
  const approvePlanVersion = useCallback(async (version: number): Promise<AgentPlan | null> => {
    if (!sessionId || planBusy || !ownsSession()) return null;
    planReadRevisionRef.current += 1;
    setPlanBusy(true);setPlanError(null);
    try {
      const result = await approveAgentPlan(projectRoot,sessionId,version);
      if (!ownsSession()) return null;
      latestPlanRef.current=result.plan;setPlan(result.plan);
      await refreshPlan();
      return result.plan;
    } catch (reason) {
      if (ownsSession()) setPlanError(reason instanceof Error ? reason.message : "Could not approve plan.");
      return null;
    } finally { if (ownsSession()) setPlanBusy(false); }
  }, [projectRoot,sessionId,ownsSession,planBusy,refreshPlan]);
  const approvePlan = useCallback(async (version: number) => { await approvePlanVersion(version); }, [approvePlanVersion]);
  const queueTurnMessage = useCallback(async (kind: "steer"|"follow_up", text: string) => {
    if (!sessionId || !text.trim() || queueMessageBusy || !ownsSession()) return;
    setQueueMessageBusy(true);setQueueMessageNotice(null);
    try {
      await queueAgentTurnMessage(projectRoot,sessionId,kind,text.trim());
      if (ownsSession()) {if (latestPromptRef.current === text) setPrompt("");setQueueMessageNotice(kind === "steer" ? "Direction queued for the next tool boundary." : "Follow-up queued after this turn.");}
    } catch(reason) {
      if (ownsSession()) setError(reason instanceof Error ? reason.message : "Could not queue message.");
    } finally {if (ownsSession()) setQueueMessageBusy(false);}
  }, [projectRoot,sessionId,ownsSession,queueMessageBusy,setPrompt]);
  const runContinuation = useCallback(async (turnId?: string) => {
    if (!sessionId || isSubmitting || activeTurnControllerRef.current) return;
    if (!turnId && (["running","working","cancelling"].includes(sessionStatus) || durableTurns.length)) return;
    if (!ownsSession()) return;
    const controller = new AbortController();
    activeTurnControllerRef.current=controller;activeTurnSessionIdRef.current=sessionId;
    setIsSubmitting(true);setActiveTurnStartedAt(Date.now());setError(null);
    try {
      while (modelWrite.current) if (!await modelWrite.current) return;
      if (controller.signal.aborted || !ownsSession()) return;
      const result = turnId ? await resumeAgentTurn(projectRoot,sessionId,turnId,controller.signal) : await continueAgentTurn(projectRoot,sessionId,{
        execution_mode:executionMode,execution_policy:executionPolicy,...(isGlobalScope ? {context_packet:contextPacket} : {}),
      },controller.signal);
      if (!ownsSession() || controller.signal.aborted) return;
      sessionRevision.current += 1;
      presentSession(result.session, result.status ?? "idle");
      if (result.session.execution_mode) setSessionMode(result.session.execution_mode);
      void refreshNavigation(sessionId,sessionScope);
    } catch(reason) {
      if (ownsSession()) setError(controller.signal.aborted ? null : reason instanceof Error ? reason.message : "Could not continue turn.");
    } finally {
      if(activeTurnControllerRef.current===controller){activeTurnControllerRef.current=null;activeTurnSessionIdRef.current=null;}
      if(ownsSession()){setIsSubmitting(false);setActiveTurnStartedAt(null);}
    }
  }, [projectRoot,sessionId,ownsSession,isSubmitting,sessionStatus,durableTurns,executionMode,executionPolicy,isGlobalScope,contextPacket,sessionScope,refreshNavigation,presentSession,setSessionMode]);
  useEffect(() => {
    const pending = firstFitCommentary;
    if (!pending) return;
    if (pending.projectRoot !== projectRoot) {
      firstFitCommentary = null;
      return;
    }
    if (pending.sessionId !== linkedSessionId || pending.run !== searchParams.get("run")) return;
    if (sessionId === linkedSessionId && currentSessionRef.current === sessionId) {
      firstFitCommentary = null;
      void runContinuation();
    }
  }, [projectRoot, linkedSessionId, searchParams, sessionId, runContinuation]);
  const continueTurn = useCallback(() => runContinuation(),[runContinuation]);
  const resumeTurn = useCallback((turnId: string) => runContinuation(turnId),[runContinuation]);
  const endTurn = useCallback(async (turnId: string) => {
    if (!sessionId || isSubmitting || activeTurnControllerRef.current) return;
    if (!ownsSession()) return;
    setIsSubmitting(true);setError(null);
    try {
      const result = await endAgentTurn(projectRoot,sessionId,turnId);
      if (!ownsSession()) return;
      sessionRevision.current += 1;
      presentSession(result.session, result.status ?? "idle");
    } catch(reason) {
      if (ownsSession()) setError(reason instanceof Error ? reason.message : "Could not end turn.");
    } finally {
      if(ownsSession()){setIsSubmitting(false);}
    }
  }, [projectRoot,sessionId,ownsSession,isSubmitting,presentSession]);

  const approveAndRunPlan = useCallback(async (version: number) => {
    const admissible = () => {
      const current = latestAdmissionRef.current;
      return current.executionMode === "auto" && !current.isSubmitting && !activeTurnControllerRef.current
        && !["running","working","cancelling"].includes(current.sessionStatus) && current.durableTurns.length === 0
        && ownsSession();
    };
    if (!sessionId || !admissible() || latestPlanRef.current?.version !== version) return;
    const approved = await approvePlanVersion(version);
    if (!approved || !admissible()) return;
    const current = latestPlanRef.current;
    if (approved.version !== version || approved.approved_version !== version || approved.status !== "approved"
        || current?.plan_id !== approved.plan_id || current.version !== version
        || current.approved_version !== version || current.status !== "approved") {
      setPlanError("The plan changed. Review the current version before running it.");
      return;
    }
    await runContinuation();
  }, [sessionId,ownsSession,approvePlanVersion,runContinuation]);

  const sendPrompt = useCallback(async (value = prompt, attachments: AgentMessage["attachments"] = []) => {
    const question = value.trim();
    if (!question || isSubmitting || activeTurnControllerRef.current || confirmationControllerRef.current || ["running","working","cancelling"].includes(sessionStatus)) return;
    if (durableTurns.length) {setError("An unfinished turn needs recovery. Resume the original turn before sending a new request.");return;}
    const requestScope = sessionScope;
    if (activeScopeRef.current !== requestScope) return;
    optimisticMessageCounterRef.current += 1;
    const optimisticMessage: AgentMessage = {
      entry_id: `local-user-${optimisticMessageCounterRef.current}`,
      at: new Date().toISOString(),
      role: "user",
      content: question,
      name: null,
      stop_reason: null,
      error: null,
      navigation: [],
      ...(attachments?.length ? { attachments } : {}),
    };
    setMessages((current) => [...current, optimisticMessage]);
    const setup = { question };
    pendingPrompt.current = setup;
    setPromptState("");
    setIsSubmitting(true);
    setActiveTurnStartedAt(Date.now());
    setError(null);
    feed.start();
    const controller = new AbortController();
    activeTurnControllerRef.current = controller;
    activeTurnSessionIdRef.current = null;
    try {
      while (modelWrite.current) if (!await modelWrite.current) {
        if (activeScopeRef.current === requestScope) setMessages(current => current.filter(message => message !== optimisticMessage));
        return;
      }
      if (controller.signal.aborted || activeScopeRef.current !== requestScope) return;
      let activeSessionId = sessionId;
      const focus = {
        kind: resolvedFocus.focus.kind,
        id: unified && resolvedFocus.focus.kind === "project" ? "current"
          : unified && resolvedFocus.focus.kind === "node" ? resolvedFocus.nodeKey ?? resolvedFocus.focus.id
          : resolvedFocus.focus.id,
        ...(!genesisDraft && resolvedFocus.runId ? {run_id: resolvedFocus.runId} : {}),
        label: focusLabel,
      };
      if (!activeSessionId) {
        const role: AgentRole = isGlobalScope ? "main" : "chain";
        const created = await createAgentSession(projectRoot, {
          role,
          chain_id: isGlobalScope
            ? `project:${projectRoot}`
            : forest
              ? `chain:${scopeRunId}`
              : `run:${scopeRunId}`,
          run_id: isGlobalScope ? undefined : scopeRunId,
          context_packet: contextPacket,
          focus,
        });
        activeSessionId = created.session_id;
        if (activeScopeRef.current !== requestScope) return;
        currentSessionRef.current = activeSessionId;
        setSessionId(activeSessionId);
        if (!linkedSessionId) writeConversation(storageKey, activeSessionId);
      }
      if (controller.signal.aborted) return;
      activeTurnSessionIdRef.current = activeSessionId;
      pendingPrompt.current = null;
      if (!latestPromptRef.current || latestPromptRef.current === value) setPrompt("");
      const result = await sendAgentTurn(
        projectRoot,
        activeSessionId,
        question,
        controller.signal,
        isGlobalScope && !(linkedSessionId && loadedChain) ? (contextPacket as Record<string, unknown>) : undefined,
        executionPolicy,
        executionMode,
        (attachments ?? []).map((item) => item.attachment_id),
        focus,
      );
      if (!isCurrent(requestScope, activeSessionId) || activeTurnControllerRef.current !== controller || controller.signal.aborted) return;
      sessionRevision.current += 1;
      presentSession(result.session, result.status ?? "idle");
      void refreshNavigation(activeSessionId, requestScope);
    } catch (requestError) {
      if (activeScopeRef.current !== requestScope) return;
      if (controller.signal.aborted) {
        setError(null);
        setSessionStatus("cancelled");
      } else {
        setTurnError(requestError instanceof Error ? requestError.message : "Agent turn failed");
        setSessionStatus("failed");
      }
    } finally {
      if (activeTurnControllerRef.current === controller) {
        activeTurnControllerRef.current = null;
        activeTurnSessionIdRef.current = null;
      }
      if (activeScopeRef.current === requestScope) {
        if (pendingPrompt.current === setup) {
          pendingPrompt.current = null;
          if (!latestPromptRef.current) setPrompt(question);
        }
        setIsSubmitting(false);
        setActiveTurnStartedAt(null);
      }
    }
  }, [contextPacket, isCurrent, feed, presentSession, executionPolicy, executionMode, sessionStatus, durableTurns, forest, isGlobalScope, isSubmitting, linkedSessionId, projectRoot, prompt, refreshNavigation, resolvedFocus, runId, focusLabel, scopeRunId, sessionId, sessionScope, storageKey, unified, genesisDraft, loadedChain]);

  const abortTurn = useCallback(async () => {
    const controller = activeTurnControllerRef.current;
    const requestScope = sessionScope;
    if (confirmationControllerRef.current) {
      confirmationControllerRef.current.abort();
      if (!controller) return;
    }
    if (!isSubmitting && !["running","working","cancelling"].includes(sessionStatus)) return;
    const activeSessionId = activeTurnSessionIdRef.current ?? sessionId;
    setError(null);
    setSessionStatus("cancelling");
    if (activeSessionId) {
      try {
        await abortAgentTurn(projectRoot, activeSessionId);
      } catch (reason) {
        if (!(reason instanceof ApiError && reason.status === 409 && reason.code === "AGENT_TURN_NOT_ACTIVE")) {
          if (activeScopeRef.current !== requestScope || currentSessionRef.current !== activeSessionId
              || (controller && activeTurnControllerRef.current !== controller)) return;
          const detail = reason instanceof Error ? ` ${reason.message}` : "";
          setError(`Could not confirm a stop. The server may still be running. Retry Stop or inspect the original turn before starting another request.${detail}`);
          setSessionStatus((current) => current === "cancelling"
            ? (isSubmitting || sessionStatus === "cancelling" ? "running" : sessionStatus) : current);
          return;
        }
        if (!controller && isCurrent(requestScope, activeSessionId)) {
          const version = sessionRevision.current;
          setProjectionRevision(rev => rev + 1);
          try {
            const latest = await getAgentSession(projectRoot, activeSessionId);
            if (isCurrent(requestScope, activeSessionId) && latest.session_id === activeSessionId
                && version === sessionRevision.current) presentSession(latest);
          } catch {
            if (isCurrent(requestScope, activeSessionId)) setError("Could not reload the stopped turn. Retry Stop.");
          }
          return;
        }
      }
    }
    if (activeScopeRef.current !== requestScope
        || (activeSessionId && currentSessionRef.current !== activeSessionId)
        || (controller && activeTurnControllerRef.current !== controller)) return;
    controller?.abort();
    if (controller) setSessionStatus("cancelled");
  }, [isSubmitting, projectRoot, sessionId, sessionStatus, sessionScope, isCurrent, presentSession]);

  const confirmProposals = useCallback(async (proposalIds: string[], options?: { grantSession: true }) => {
    if (!sessionId || confirmationBusyId !== null || confirmationControllerRef.current) return;
    const requestScope = sessionScope;
    if (!ownsSession()) return;
    const selected = proposalIds.map(id => proposals.find(item => item.proposal_id === id));
    if (!selected.length || new Set(proposalIds).size !== selected.length
        || selected.some(item => !item || item.status !== "pending")) return;
    const batch = selected as AgentProposal[];
    if (batch.some(item => item.session_id !== sessionId) || (batch.length > 1 && !groupPendingProposals(proposals, capabilityCatalog).some(group =>
      batch.every(item => group.includes(item))))) {
      setError("These proposals require separate confirmations.");
      return;
    }
    const ownership = contextPacket.ownership;
    const activeHead = ownership && typeof ownership === "object"
      ? (ownership as { active_head_run_id?: unknown }).active_head_run_id
      : undefined;
    const controller = new AbortController();
    confirmationControllerRef.current = controller;
    setConfirmationBusyId(batch[0].proposal_id);
    setError(null);
    try {
      for (const proposal of batch) {
        if (controller.signal.aborted || !ownsSession()) return;
        const latest = latestProposalsRef.current.find(item => item.proposal_id === proposal.proposal_id);
        if (!latest || latest.session_id !== sessionId || latest.status !== "pending" || latest.revision !== proposal.revision || latest.fingerprint !== proposal.fingerprint) {
          throw new Error("A selected proposal changed. Review it before confirming again.");
        }
        const proposalId = proposal.proposal_id;
        setConfirmationBusyId(proposalId);
        const { firstFit, activeHeadRunId } = confirmationBinding(proposal, activeHead, forest?.activeRunId ?? runId);
        const result = await confirmAgentProposal(projectRoot, sessionId, proposalId, {
          revision: proposal.revision,
          fingerprint: proposal.fingerprint,
          ...(!firstFit && { active_head_run_id: activeHeadRunId }),
          ...(options?.grantSession && { grant_session: true }),
        });
        if (!ownsSession()) return;
        verifyProposal(result.proposal, sessionId, proposal);
        verifyOperation(result.operation, proposal);
        sessionRevision.current++;
        setProposals((current) => current.map((item) => (
          item.proposal_id === proposalId ? result.proposal : item
        )));
        let operation = toOperationStatus(result.operation);
        setActiveOperation(operation);
        while (!TERMINAL_OPERATION_STATUSES.has(operation.status)) {
          if (controller.signal.aborted || !ownsSession()) return;
          await new Promise<void>((resolve) => {
            const finish = () => {
              clearTimeout(timer);
              controller.signal.removeEventListener("abort", finish);
              resolve();
            };
            const timer = setTimeout(finish, 1500);
            controller.signal.addEventListener("abort", finish, { once: true });
          });
          if (controller.signal.aborted || !ownsSession()) return;
          const reconciled = await reconcileAgentOperation(
            projectRoot,
            sessionId,
            operation.record_id,
          );
          if (controller.signal.aborted || !ownsSession()) return;
          verifyOperation(reconciled.operation, proposal, operation.record_id);
          operation = toOperationStatus(reconciled.operation);
          setActiveOperation(operation);
        }
        if (firstFit && operation.status === "completed" && operation.target_run_id) {
          const run = operation.target_run_id;
          if (!controller.signal.aborted) firstFitCommentary = { projectRoot, sessionId, run };
          setSearchParams(current => {
            const next = new URLSearchParams(current);
            next.set("run", run);
            next.set("view", "table");
            next.set("agent_session", sessionId);
            next.delete("focus");
            return next;
          }, { replace: true });
          forest?.refetch?.();
          return;
        }
        if (controller.signal.aborted) return;
        void refreshNavigation(sessionId, requestScope);
        if (!ownsSession()) return;
        if (operation.status !== "completed") {
          const untouched = proposalIds.length - proposalIds.indexOf(proposalId) - 1;
          if (untouched > 0) setError("Remaining proposals were not run.");
          return;
        }
      }
      if (!controller.signal.aborted && ownsSession()) await runContinuation();
    } catch (requestError) {
      if (!ownsSession()) return;
      setError(requestError instanceof Error ? requestError.message : "Proposal confirmation failed");
    } finally {
      if (confirmationControllerRef.current === controller) confirmationControllerRef.current = null;
      if (ownsSession()) setConfirmationBusyId(null);
    }
  }, [capabilityCatalog, confirmationBusyId, contextPacket, forest, setSearchParams, projectRoot, proposals, ownsSession, refreshNavigation, runContinuation, runId, sessionId, sessionScope]);
  const confirmProposal = useCallback((proposalId: string, options?: { grantSession: true }) =>
    confirmProposals([proposalId], options), [confirmProposals]);

  const declineProposal = useCallback(async (proposalId: string, reason?: string) => {
    if (!sessionId || confirmationBusyId !== null || confirmationControllerRef.current) return false;
    const requestScope = sessionScope;
    if (!ownsSession()) return false;
    const proposal = proposals.find((item) => item.proposal_id === proposalId);
    if (!proposal || proposal.session_id !== sessionId || proposal.status !== "pending") return false;
    const controller = new AbortController();
    confirmationControllerRef.current = controller;
    setConfirmationBusyId(proposalId);
    setError(null);
    try {
      const result = await declineAgentProposal(projectRoot, sessionId, proposalId,
        { revision: proposal.revision, fingerprint: proposal.fingerprint, reason });
      if (!ownsSession()) return false;
      verifyProposal(result.proposal, sessionId, proposal);
      sessionRevision.current++;
      setProposals((current) => current.map((item) => (
        item.proposal_id === proposalId ? result.proposal : item
      )));
      void refreshNavigation(sessionId, requestScope);
      if (ownsSession() && !controller.signal.aborted && result.continue_after_decline) {
        await runContinuation();
      }
      return true;
    } catch (requestError) {
      if (ownsSession()) {
        setError(requestError instanceof Error ? requestError.message : "Proposal decline failed");
      }
      return false;
    } finally {
      if (confirmationControllerRef.current === controller) confirmationControllerRef.current = null;
      if (ownsSession()) setConfirmationBusyId(null);
    }
  }, [confirmationBusyId, projectRoot, proposals, ownsSession, refreshNavigation, runContinuation, sessionId, sessionScope]);

  const reviseProposal = useCallback(async (
    proposalId: string,
    baseRevision: number,
    changes: Record<string, unknown>,
  ) => {
    if (!sessionId || confirmationBusyId !== null) return false;
    const requestScope = sessionScope;
    if (!ownsSession()) return false;
    const proposal = proposals.find((item) => item.proposal_id === proposalId);
    if (!proposal || proposal.session_id !== sessionId || proposal.status !== "pending") return false;
    setConfirmationBusyId(proposalId);
    setError(null);
    try {
      const result = await reviseAgentProposal(projectRoot, sessionId, proposalId, {
        base_revision: baseRevision,
        changes,
      });
      if (!ownsSession()) return false;
      verifyProposal(result.proposal, sessionId, proposal, true);
      sessionRevision.current++;
      setProposals((current) => current.map((item) => (
        item.proposal_id === proposalId ? result.proposal : item
      )));
      void refreshNavigation(sessionId, requestScope);
      return true;
    } catch (requestError) {
      if (ownsSession()) {
        setError(requestError instanceof Error ? requestError.message : "Proposal revision failed");
      }
      return false;
    } finally {
      if (ownsSession()) setConfirmationBusyId(null);
    }
  }, [confirmationBusyId, projectRoot, proposals, ownsSession, refreshNavigation, sessionId, sessionScope]);

  const forkFromMessage = useCallback(async (
    entryId: string,
    sourceRef: AgentNavigationRef,
  ) => {
    if (!sessionId || confirmationBusyId !== null) return false;
    if (sourceRef.kind !== "graph_node") return false;
    const sourceRunId = sourceRef.href.run_id;
    const sourceNodeRef = sourceRef.href.node_ref;
    if (!sourceRunId || !sourceNodeRef) return false;
    const requestScope = sessionScope;
    if (!ownsSession()) return false;
    const activeHeadRunId = forest?.activeRunId ?? runId;
    const busyId = `fork:${entryId}`;
    setConfirmationBusyId(busyId);
    setError(null);
    try {
      const result = await createAgentForkProposal(projectRoot, {
        session_id: sessionId,
        source_run_id: sourceRunId,
        source_node_ref: sourceNodeRef,
        source_session_entry_id: entryId,
        active_head_run_id: activeHeadRunId,
      });
      if (!ownsSession()) return false;
      verifyProposal(result.proposal, sessionId);
      sessionRevision.current++;
      setProposals((current) => [
        ...current.filter((item) => item.proposal_id !== result.proposal.proposal_id),
        result.proposal,
      ]);
      navigation?.(result.navigation);
      void refreshNavigation(sessionId, requestScope);
      return true;
    } catch (requestError) {
      if (ownsSession()) {
        setError(requestError instanceof Error ? requestError.message : "Agent fork proposal failed");
      }
      return false;
    } finally {
      if (ownsSession()) setConfirmationBusyId(null);
    }
  }, [confirmationBusyId, forest, navigation, projectRoot, ownsSession, refreshNavigation, runId, sessionId, sessionScope]);

  const historyAction = useCallback(async (
    run: (id: string) => Promise<AgentSession | Awaited<ReturnType<typeof forkAgentSession>>>,
    failure: string, compact = false,
  ) => {
    if (isSubmitting || !sessionId || !isCurrent(sessionScope, sessionId)) return;
    const revision = ++historyRevision.current;
    const owns = () => isCurrent(sessionScope, sessionId) && revision === historyRevision.current;
    const version = sessionRevision.current;
    setCompacting(compact);
    setError(null);
    try {
      const change = await run(sessionId);
      if (!owns() || version !== sessionRevision.current || activeTurnControllerRef.current) return;
      sessionRevision.current++;
      if (!("session" in change)) {
        if (change.session_id !== sessionId) throw new Error(failure);
        if (compact) setServerContext(change.context ?? null);
        else setChapters(change.chapters ?? []);
        return;
      }
      const { session, lineage, restored_prompt } = change;
      restoredSessionRef.current = session;
      if (!linkedSessionId || lineage) writeConversation(storageKey, session.session_id);
      if (linkedSessionId) {
        const params = new URLSearchParams(searchParams);
        params.set("agent_session", session.session_id);
        params.delete("operation");
        params.delete("diff");
        setSearchParams(params, { replace: true });
      }
      if (lineage) {
        if (lineage.run_id) forest?.setActiveRunId(lineage.run_id);
        const focus = lineage.focus;
        conversationFocus.clear();
        workbench.dispatch.setAgentFocus(focus ? {kind:focus.kind,id:focus.id,runId:focus.run_id ?? undefined} : null);
      }
      if (restored_prompt) setPrompt(restored_prompt);
      if (!linkedSessionId || session.session_id === linkedSessionId) setConversationVersion(value => value + 1);
    } catch (error) {
      if (owns()) setError(error instanceof Error ? error.message : failure);
    } finally {
      if (owns()) setCompacting(false);
    }
  }, [isSubmitting, isCurrent, sessionId, sessionScope, storageKey, linkedSessionId, searchParams,
    setSearchParams, forest, workbench.dispatch, setPrompt, conversationFocus]);
  const history = useMemo(() => ({
    rewindTo: (entry: string) => historyAction(id => rewindAgentSession(projectRoot, id, entry), "Could not restore the analysis"),
    forkConversation: (entry: string) => historyAction(id => forkAgentSession(projectRoot, id, entry), "Could not fork the conversation"),
    pinChapter: (entry: string, title: string) => historyAction(id => pinAgentChapter(projectRoot, id, entry, title), "Could not pin the chapter"),
    unpinChapter: (entry: string) => historyAction(id => unpinAgentChapter(projectRoot, id, entry), "Could not remove the chapter"),
    compactConversation: (focus?: string) => historyAction(id => compactAgentSession(projectRoot, id, focus), "Could not summarize the conversation", true),
  }), [historyAction, projectRoot]);
  const switchConversation = useCallback((nextSessionId: string | null) => {
    if (isSubmitting) return;
    const link = !unified && nextSessionId;
    picked.current = link ? { projectRoot, id: link } : null;
    if (!link) writeConversation(storageKey, nextSessionId);
    if (link || searchParams.get("agent_session")) {
      const next = new URLSearchParams(searchParams);
      if (link) next.set("agent_session", link);
      else next.delete("agent_session");
      next.delete("operation");
      next.delete("diff");
      next.delete("agent_entry");
      setSearchParams(next, { replace: true });
    } else {
      setConversationVersion((version) => version + 1);
    }
  }, [isSubmitting, searchParams, setSearchParams, storageKey, projectRoot, unified]);
  const newConversation = useCallback(() => switchConversation(null), [switchConversation]);
  const openConversation = useCallback((nextSessionId: string) => switchConversation(nextSessionId), [switchConversation]);

  const value = useMemo<AgentSurfaceContextValue>(() => ({
    executionMode,setExecutionMode,showPlan,planViewRequest,plan,planVersions,planBusy,planError,refreshPlan,savePlan,approvePlan,approveAndRunPlan,
    planVerification,planVerificationBusy,planVerificationError,verifyPlan,readPlanPreflight,
    durableTurns,continueTurn,resumeTurn,endTurn,queueTurnMessage,queueMessageBusy,queueMessageNotice,
    messages,
    prompt,
    setPrompt,
    executionPolicy,
    setExecutionPolicy,
    sendPrompt,
    abortTurn,
    isSubmitting,
    error,
    errorFromTurn,
    scopeLabel,
    focusPicker,
    contextUsedTokens,
    contextWindowTokens,
    contextPercent,
    contextWindowAssumed,
    attachFile: (file: File) => uploadAgentAttachment(projectRoot, file),
    attachmentUrl: (attachmentId: string) => agentAttachmentUrl(projectRoot, attachmentId),
    compactAtTokens: serverContext?.compact_at_tokens ?? null,
    contextBreakdown: serverContext?.breakdown ?? [],
    compacting,
    sessionId,
    conversationTitle,
    newConversation,
    openConversation,
    model,
    modelOptions,
    setModel,
    setModelSettings,
    sessionStatus,
    proposals,
    confirmationBusyId,
    confirmProposal,
    confirmProposals,
    declineProposal,
    reviseProposal,
    forkFromMessage,
    chapters,
    ...history,
    openNavigation: navigation ?? undefined,
    navigationLinks,
    hierarchy,
    activeOperation,
    feed,
    activeTurnStartedAt,
    capabilityCatalog,
  }), [
    executionMode,showPlan,planViewRequest,plan,planVersions,planBusy,planError,refreshPlan,savePlan,approvePlan,approveAndRunPlan,
    planVerification,planVerificationBusy,planVerificationError,verifyPlan,readPlanPreflight,
    durableTurns,continueTurn,resumeTurn,endTurn,queueTurnMessage,queueMessageBusy,queueMessageNotice,
    activeOperation,
    contextPercent,
    contextUsedTokens,
    contextWindowTokens,
    contextWindowAssumed,
    serverContext,
    compacting,
    sessionId,
    conversationTitle,
    newConversation,
    openConversation,
    error,
    errorFromTurn,
    isSubmitting,
    messages,
    navigationLinks,
    hierarchy,
    model,
    modelOptions,
    prompt,
    executionPolicy,
    scopeLabel,
    focusPicker,
    sendPrompt,
    abortTurn,
    setModel,
    setModelSettings,
    sessionStatus,
    proposals,
    confirmationBusyId,
    confirmProposal,
    confirmProposals,
    declineProposal,
    reviseProposal,
    forkFromMessage,
    chapters,
    history,
    navigation,
    feed,
    activeTurnStartedAt,
    capabilityCatalog,
  ]);

  return <AgentSurfaceContext.Provider value={value}>{children}</AgentSurfaceContext.Provider>;
}
