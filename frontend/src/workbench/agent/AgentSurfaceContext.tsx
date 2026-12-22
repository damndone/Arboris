import { createContext, lazy, useContext, useLayoutEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";
import { useAgentEnabled } from "../featureFlags";
import { OptionalAgent } from "../lazyViews";
import { emptyProgress, type createAgentFeed, type AgentProgress, type AgentOperationStatus } from "./agentSurfaceHelpers";
import type { AgentPlan, AgentPlanPatch, AgentPlanVersion, AgentPlanPreflight, AgentPlanVerification, AgentDurableTurn, AgentChapter, AgentCapabilityCatalog, AgentHierarchyNode, AgentMessage, AgentModelOption, AgentModelSettings, AgentNavigationRef, AgentProposal } from "./agentTypes";

export interface AgentSurfaceContextValue extends Partial<AgentProgress> {
  feed?: ReturnType<typeof createAgentFeed>;
  executionMode?: "ask" | "auto";
  setExecutionMode?: (mode: "ask" | "auto") => void;
  /** Reveal the current plan without approving or executing it. */
  showPlan?: () => void;
  planViewRequest?: number;
  plan?: AgentPlan | null;
  planVersions?: AgentPlanVersion[];
  planBusy?: boolean;
  planError?: string | null;
  planVerification?: AgentPlanVerification | null;
  planVerificationBusy?: boolean;
  planVerificationError?: string | null;
  verifyPlan?: () => Promise<void>;
  readPlanPreflight?: () => Promise<AgentPlanPreflight>;
  refreshPlan?: () => Promise<void>;
  savePlan?: (draft: AgentPlanPatch) => Promise<void>;
  approvePlan?: (version: number) => Promise<void>;
  approveAndRunPlan?: (version: number) => Promise<void>;
  durableTurns?: AgentDurableTurn[];
  continueTurn?: () => Promise<void>;
  resumeTurn?: (turnId: string) => Promise<void>;
  /** End an unfinished turn as failed; no model request and no step is rerun. */
  endTurn?: (turnId: string) => Promise<void>;
  queueTurnMessage?: (kind: "steer" | "follow_up", text: string) => Promise<void>;
  queueMessageBusy?: boolean;
  queueMessageNotice?: string | null;
  messages: AgentMessage[];
  prompt: string;
  setPrompt: (value: string) => void;
  executionPolicy?: "auto_read_only" | "proposal_only";
  setExecutionPolicy?: (value: "auto_read_only" | "proposal_only") => void;
  sendPrompt: (value?: string, attachments?: AgentMessage["attachments"]) => Promise<void>;
  attachFile?: (file: File) => Promise<NonNullable<AgentMessage["attachments"]>[number]>;
  attachmentUrl?: (attachmentId: string) => string;
  abortTurn: () => Promise<void>;
  isSubmitting: boolean;
  error: string | null;
  /** True when `error` is a failure of the Agent turn itself; false for a refused or failed UI action. */
  errorFromTurn?: boolean;
  scopeLabel: string;
  focusPicker?: {
    options: { key: string; label: string }[];
    current: string;
    disabled: boolean;
    choose: (key: string) => void;
  };
  contextUsedTokens: number;
  contextWindowTokens: number | null;
  contextPercent: number | null;
  /** The model declares no window; ``contextWindowTokens`` is the server's assumption. */
  contextWindowAssumed?: boolean;
  /** Above this the earlier conversation is summarized before the next step. */
  compactAtTokens?: number | null;
  contextBreakdown?: { label: string; tokens: number }[];
  /** Summarize the earlier conversation now (optionally keeping something in particular). */
  compactConversation?: (focus?: string) => Promise<void>;
  compacting?: boolean;
  /** The conversation shown, once it has been started. */
  sessionId?: string | null;
  conversationTitle?: string | null;
  /** Start a new conversation for this view (the current one stays in the list). */
  newConversation?: () => void;
  /** Continue another of the project's conversations in this view. */
  openConversation?: (sessionId: string) => void;
  model: string;
  modelOptions: AgentModelOption[];
  setModel: (value: string) => Promise<void>;
  /** Save the thinking effort or context window of one of the active provider's models. */
  setModelSettings?: (requestModel: string, patch: AgentModelSettings) => Promise<void>;
  sessionStatus: string;
  proposals: AgentProposal[];
  confirmationBusyId: string | null;
  confirmProposal: (proposalId: string, options?: { grantSession: true }) => Promise<void>;
  confirmProposals?: (proposalIds: string[]) => Promise<void>;
  declineProposal: (proposalId: string, reason?: string) => Promise<boolean>;
  reviseProposal: (
    proposalId: string,
    baseRevision: number,
    changes: Record<string, unknown>,
  ) => Promise<boolean>;
  forkFromMessage: (entryId: string, sourceRef: AgentNavigationRef) => Promise<boolean>;
  /** Messages pinned as chapters in this conversation. */
  chapters?: AgentChapter[];
  /** Go back to just before one of your messages; its text returns to the input. */
  rewindTo?: (entryId: string) => Promise<void>;
  /** Continue in a new conversation sharing this one up to a message. */
  forkConversation?: (entryId: string) => Promise<void>;
  pinChapter?: (entryId: string, title: string) => Promise<void>;
  unpinChapter?: (entryId: string) => Promise<void>;
  openNavigation?: (ref: AgentNavigationRef) => boolean;
  navigationLinks: AgentNavigationRef[];
  hierarchy: AgentHierarchyNode | null;
  activeOperation: AgentOperationStatus | null;
  activeTurnStartedAt?: number | null;
  capabilityCatalog?: AgentCapabilityCatalog | null;
}

export const AgentSurfaceContext = createContext<AgentSurfaceContextValue | null>(null);

export function useAgentSurface(): AgentSurfaceContextValue {
  const context = useContext(AgentSurfaceContext);
  if (!context) throw new Error("useAgentSurface must be used inside AgentSurfaceProvider");
  return context;
}

export function useAgentSurfaceOptional(): AgentSurfaceContextValue | null {
  return useContext(AgentSurfaceContext);
}

const noFeed = () => () => {};

export function useAgentProgress<K extends keyof AgentProgress>(agent: AgentSurfaceContextValue, field: K): AgentProgress[K] {
  const feed = agent.feed;
  const read = () => {
    const snapshot: AgentProgress = feed?.snapshot() ?? { ...emptyProgress, ...agent };
    return snapshot[field];
  };
  return useSyncExternalStore(feed?.subscribe ?? noFeed, read, read);
}

const Runtime = lazy(() => import("./AgentSurfaceRuntime").then(m => ({ default: m.AgentSurfaceProvider })));

type Surface = { projectRoot: string; value: AgentSurfaceContextValue };

function ShareSurface({ projectRoot, publish }: { projectRoot: string; publish: (state: Surface | null) => void }) {
  const value = useAgentSurface();
  useLayoutEffect(() => {
    publish({ projectRoot, value });
    return () => publish(null);
  }, [projectRoot, publish, value]);
  return null;
}

export function AgentSurfaceProvider({ projectRoot, runId, children }: { projectRoot: string; runId: string; children: ReactNode }) {
  const enabled = useAgentEnabled();
  const [surface, publish] = useState<Surface | null>(null);
  const driver = useMemo(() => enabled && (
    <OptionalAgent key={projectRoot}>
      <Runtime projectRoot={projectRoot} runId={runId}>
        <ShareSurface projectRoot={projectRoot} publish={publish} />
      </Runtime>
    </OptionalAgent>
  ), [enabled, projectRoot, runId]);
  const value = enabled && surface?.projectRoot === projectRoot ? surface.value : null;
  return <AgentSurfaceContext.Provider value={value}>{driver}{children}</AgentSurfaceContext.Provider>;
}
