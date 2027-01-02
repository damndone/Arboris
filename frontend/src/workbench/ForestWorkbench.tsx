import { type AppShellStatusContext, EMPTY_FOCUS, type LegacyFocusProbe, type PendingFocusTarget, type WorkbenchHomeProps } from "./workbenchPanelUi";
import "../lineage/tokens/lineage.css";
import "./panelHost.css";
import { WorkbenchShell } from "./WorkbenchShell";
import { LegacyGraphWorkbench } from "./WorkbenchRouteContainer";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { useNavigate, useOutletContext, useSearchParams } from "react-router-dom";
import { ErrorBanner, Loading } from "../lineage/statusViews";
import { WorkbenchStateProvider, type DocumentPanelMemory } from "./WorkbenchStateProvider";
import { CompareProvider } from "../lineage/compare/CompareContext";
import { LineageBridge } from "./LineageBridge";
import { VIEWS_NEEDING_DATA, WorkspaceProjectStart } from "../workspace/WorkspaceProjectStart";
import { ProjectRootProvider } from "./ProjectRootContext";
import { failureReason, isBlockingIssue } from "../workspace/runOverview";
import { RailRefreshContext } from "./RailRefreshContext";
import { useForestData } from "../lineage/hooks/useForestData";
import { forestToGraphViewModel } from "./forestModel";
import { ForestContext } from "./ForestContext";
import { RerunProvider, type RerunArgs, type RerunReceipt } from "../lineage/detail/RerunContext";
import { LlmProviderManager } from "./lazyViews";
import { SettingsFrame } from "../settings/SettingsFrame";
import { WorkspaceTopbar } from "../workspace/WorkspaceTopbar";
import type { ViewMode } from "./state/urlSchema";
import type { OpenSettings, SettingsSection } from "../settings/settingsSection";
import { draftReducer, emptyRegistry } from "../lineage/drafts/draftRegistry";
import { mergeDraftsIntoModel } from "../lineage/drafts/mergeDraftsIntoModel";
import { DraftActionsProvider } from "../lineage/drafts/DraftActionsContext";
import { GenesisWizard } from "../lineage/drafts/GenesisWizard";
import { NewAnalysisDialog } from "../lineage/drafts/NewAnalysisDialog";
import { useDraftHandlers } from "./useDraftHandlers";
import { runOverviewUrl } from "./projectSlug";
import { getRunGraphHeadSet, fetchRunDetail, isRunTerminal, executePipelineDraft, deletePipelineDraft, waitForRunTerminal, type RerunResponseV1, type DraftExecutionResult } from "../api";
import { completeNotebookOptionExecution } from "../notebook/notebookApi";
import { usePendingRun, type PendingRun } from "./usePendingRun";
import { ReportWorkspaceProvider } from "../report/ReportWorkspaceContext";


export function ForestWorkbench({
  projectRoot,
  focusRunId,
  openGenesis = false,
  settingsRequestVersion = 0,
}: WorkbenchHomeProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { forest, loading, error, refetch } = useForestData(projectRoot);
  const appShellContext = useOutletContext<AppShellStatusContext>();
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [pendingFocusTarget, setPendingFocusTarget] =
    useState<PendingFocusTarget | null>(null);
  const [legacyFocusProbe, setLegacyFocusProbe] =
    useState<LegacyFocusProbe | null>(null);
  const [finishedFocusRuns, setFinishedFocusRuns] = useState(0);
  const [focusIndexPollAttempts, setFocusIndexPollAttempts] = useState(0);
  const [genesisWizardOpen, setGenesisWizardOpen] = useState(openGenesis);
  const [genesisFailure, setGenesisFailure] = useState<string | null>(null);
  const genesisHandoffConsumed = useRef(false);
  const [settings, setSettings] = useState<SettingsSection | "index" | null>(null);
  const openSettings: OpenSettings = (section) => setSettings(section ?? "index");
  const previousSettingsRequest = useRef(settingsRequestVersion);
  const [pendingGenesisRun, setPendingGenesisRun] =
    useState<PendingRun | null>(null);
  const [pendingRerunRun, setPendingRerunRun] = useState<PendingRun | null>(
    null,
  );
  const pendingRerunFocus = useRef<PendingFocusTarget["focus"] | null>(null);
  const [rerunReceipt, setRerunReceipt] = useState<RerunReceipt | null>(null);
  const initializedPendingQueryKey = useRef<string | null>(null);
  const [registry, dispatchDraft] = useReducer(draftReducer, undefined, emptyRegistry);
  const [draftBusy, setDraftBusy] = useState(false);
  const runBusy = draftBusy || pendingGenesisRun !== null || pendingRerunRun !== null;
  const runBusyRef = useRef(runBusy);
  runBusyRef.current = runBusy;
  const handleRunSubmitting = (submitting: boolean) => {
    if (submitting) {
      if (runBusyRef.current) throw new Error("Another run is being submitted or observed. Open that run before submitting another.");
      runBusyRef.current = true;
    }
    setDraftBusy(submitting);
  };
  const [railRefreshToken, setRailRefreshToken] = useState(0);
  const documentPanelMemory = useRef<DocumentPanelMemory | null>(null);
  useEffect(() => {
    setPendingRerunRun(current => current?.confirmTerminal ? null : current);
    setRerunReceipt(null);
  }, [projectRoot, focusRunId]);
  const focusRunIsKnownHead = useMemo(
    () => Boolean(focusRunId && forest?.heads.some((h) => h.runId === focusRunId)),
    [forest, focusRunId],
  );

  useEffect(() => {
    if (previousSettingsRequest.current === settingsRequestVersion) return;
    previousSettingsRequest.current = settingsRequestVersion;
    setSettings("index");
  }, [settingsRequestVersion]);

  useEffect(() => {
    if (searchParams.get("memory_settings") !== "1") return;
    setSettings("memory");
    const next = new URLSearchParams(searchParams);
    next.delete("memory_settings");
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  useEffect(() => {
    if (!appShellContext?.setError) return;
    if (error?.kind === "not_found") {
      appShellContext.setError("Project not found");
      return;
    }
    appShellContext.setError(null);
  }, [appShellContext?.setError, error]);

  useEffect(() => {
    if (!focusRunId || !forest || focusRunIsKnownHead) {
      if (focusIndexPollAttempts !== 0) setFocusIndexPollAttempts(0);
      return undefined;
    }
    if (focusIndexPollAttempts >= 30) return undefined;
    const timer = window.setTimeout(() => {
      setFocusIndexPollAttempts((attempts) => attempts + 1);
      void refetch();
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [
    focusIndexPollAttempts,
    focusRunId,
    focusRunIsKnownHead,
    forest,
    refetch,
  ]);

  const newestHeadRunId = useMemo(() => {
    const heads = forest?.heads ?? [];
    if (heads.length === 0) return undefined;
    return [...heads].sort((a, b) =>
      (b.createdAt ?? "").localeCompare(a.createdAt ?? ""),
    )[0].runId;
  }, [forest]);
  const resolvedRunId =
    focusRunId && focusRunIsKnownHead ? focusRunId : newestHeadRunId;

  useEffect(() => {
    const queryGenesis =
      searchParams.get("genesis") === "1" ||
      searchParams.get("open_genesis") === "1";
    if ((!openGenesis && !queryGenesis) || genesisHandoffConsumed.current) return;
    genesisHandoffConsumed.current = true;
    setGenesisWizardOpen(true);
  }, [genesisHandoffConsumed, openGenesis, searchParams]);

  useEffect(() => {
    const queryGenesis =
      searchParams.get("genesis") === "1" ||
      searchParams.get("open_genesis") === "1";
    if (!queryGenesis && !openGenesis && !genesisWizardOpen) {
      genesisHandoffConsumed.current = false;
    }
  }, [genesisWizardOpen, openGenesis, searchParams]);

  const openGenesisWizard = useCallback(() => {
    setGenesisFailure(null);
    setGenesisWizardOpen(true);
  }, []);

  const closeGenesisWizard = useCallback(() => {
    setGenesisWizardOpen(false);
    if (
      searchParams.get("genesis") !== "1" &&
      searchParams.get("open_genesis") !== "1"
    ) return;
    const next = new URLSearchParams(searchParams);
    next.delete("genesis");
    next.delete("open_genesis");
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  const legacyFocusProbeKey =
    forest && focusRunId && !focusRunIsKnownHead
      ? `${projectRoot}\u0000${focusRunId}`
      : null;

  useEffect(() => {
    if (!legacyFocusProbeKey || !focusRunId) {
      return undefined;
    }
    let cancelled = false;
    const waiting = new AbortController();
    setLegacyFocusProbe({ key: legacyFocusProbeKey, loading: true, kind: "not_indexed" });
    Promise.allSettled([
      getRunGraphHeadSet(projectRoot, focusRunId),
      fetchRunDetail(projectRoot, focusRunId),
    ])
      .then(([headSetResult, detailResult]) => {
        if (cancelled) return;
        setLegacyFocusProbe({
          key: legacyFocusProbeKey,
          loading: false,
          kind:
            detailResult.status === "fulfilled" && detailResult.value.status === "blocked"
              ? "blocked"
              : headSetResult.status === "fulfilled" &&
                    (headSetResult.value.legacy === true || !Array.isArray(headSetResult.value.heads))
                ? "legacy"
                : "not_indexed",
          reason: detailResult.status === "fulfilled" ? failureReason(detailResult.value.errors)?.full : undefined,
        });
        const status = detailResult.status === "fulfilled" ? detailResult.value.status : undefined;
        if (!status || isRunTerminal(status)) return;
        void waitForRunTerminal(projectRoot, focusRunId, { signal: waiting.signal }).then(() => {
          if (cancelled) return;
          setFinishedFocusRuns((count) => count + 1);
          void refetch();
        }, () => undefined);
      })
      .catch(() => {
        if (cancelled) return;
        setLegacyFocusProbe({
          key: legacyFocusProbeKey,
          loading: false,
          kind: "not_indexed",
        });
      });
    return () => {
      cancelled = true;
      waiting.abort();
    };
  }, [finishedFocusRuns, focusRunId, legacyFocusProbeKey, projectRoot, refetch]);

  const visibleDraftIds = useMemo<ReadonlySet<string> | undefined>(() => {
    const values = [searchParams.get("active"), searchParams.get("focus"), searchParams.get("tabs")]
      .filter((value): value is string => Boolean(value))
      .flatMap((value) => value.split(","));
    const draftIds = new Set(values.flatMap((value) => {
      if (!value.startsWith("draft:")) return [];
      const draftId = value.slice("draft:".length).split(":")[0];
      return draftId ? [draftId] : [];
    }));
    return draftIds.size > 0 ? draftIds : undefined;
  }, [searchParams]);

  const model = useMemo(
    () => {
      const base = forest
        ? forestToGraphViewModel(forest, resolvedRunId ?? "")
        : null;
      return base ? mergeDraftsIntoModel(base, registry, { visibleDraftIds }) : null;
    },
    [forest, resolvedRunId, registry, visibleDraftIds],
  );
  const validNodeKeys = useMemo<ReadonlySet<string> | undefined>(
    () => (model ? new Set(model.nodes.map((n) => n.nodeKey)) : undefined),
    [model],
  );

  const draftHandlers = useDraftHandlers({
    projectRoot,
    registry,
    dispatchDraft,
    setDraftBusy,
  });

  useEffect(() => {
    setActiveRunId(null);
  }, [focusRunId]);

  const pendingSourceRunId = searchParams.get("pending_source_run_id");
  const pendingSourceModelNodeId = searchParams.get("pending_source_model_node_id");
  const pendingSourceOpNodeId = searchParams.get("pending_source_op_node_id");
  const pendingQueryKey =
    resolvedRunId &&
    pendingSourceRunId &&
    pendingSourceModelNodeId &&
    pendingSourceOpNodeId
      ? `${resolvedRunId}:${pendingSourceRunId}:${pendingSourceModelNodeId}:${pendingSourceOpNodeId}`
      : null;

  useEffect(() => {
    if (!pendingQueryKey || !pendingSourceOpNodeId || !resolvedRunId) return;
    if (initializedPendingQueryKey.current === pendingQueryKey) return;
    initializedPendingQueryKey.current = pendingQueryKey;
    setActiveRunId(resolvedRunId);
    setPendingFocusTarget({
      runId: resolvedRunId,
      focus: {
        forest_node_key: null,
        op_node_id: pendingSourceOpNodeId,
        node_hash: null,
      },
      attempts: 0,
    });
  }, [pendingQueryKey, pendingSourceOpNodeId, resolvedRunId]);

  usePendingRun({
    pending: pendingGenesisRun,
    projectRoot,
    forest,
    refetch: () => void refetch(),
    onIndexed: (runId) => {
      setActiveRunId(runId);
      if (pendingGenesisRun?.draftId) {
        dispatchDraft({ type: "remove", draftId: pendingGenesisRun.draftId });
      }
      setPendingGenesisRun(null);
      closeGenesisWizard();
      setRailRefreshToken((t) => t + 1);
    },
    onFailed: (draftId, detail) => {
      dispatchDraft({ type: "failed", draftId });
      setGenesisFailure(failureReason(detail.errors)?.full ?? "The run stopped before a model was estimated.");
    },
    setPending: setPendingGenesisRun,
  });

  usePendingRun({
    pending: pendingRerunRun,
    projectRoot,
    forest,
    refetch: () => void refetch(),
    onIndexed: (runId) => {
      if (pendingRerunRun?.confirmTerminal) {
        setRerunReceipt(current => current?.runId === runId ? {...current, status: "completed"} : current);
      }
      setActiveRunId(runId);
      setPendingFocusTarget({
        runId,
        focus: pendingRerunFocus.current ?? EMPTY_FOCUS,
        attempts: 0,
      });
      if (pendingRerunRun?.draftId) {
        const draftId = pendingRerunRun.draftId;
        dispatchDraft({ type: "remove", draftId });
        void deletePipelineDraft(projectRoot, draftId).catch((e) =>
          console.error("draft cleanup (delete) failed post-execute", e),
        );
      }
      setPendingRerunRun(null);
      setRailRefreshToken((t) => t + 1);
    },
    onFailed: (draftId) => {
      dispatchDraft({ type: "failed", draftId });
    },
    onStatus: detail => {
      if (!pendingRerunRun?.confirmTerminal) return;
      const issue = detail.errors?.issues?.find(isBlockingIssue)
        ?? detail.errors?.issues?.[0];
      setRerunReceipt(current => current?.runId === pendingRerunRun.runId ? {
        ...current, status: detail.status === "completed" ? "indexing" : detail.status!,
        issue: issue ? `${issue.code}: ${issue.message}` : undefined,
      } : current);
      if (!["running", "queued", "cancelling", "completed"].includes(detail.status ?? "")) {
        setRailRefreshToken(token => token + 1);
      }
    },
    onUnconfirmed: message => {
      if (!pendingRerunRun?.confirmTerminal) return;
      setRerunReceipt(current => current?.runId === pendingRerunRun.runId
        ? {...current, status: "unconfirmed", issue: message} : current);
      setRailRefreshToken(token => token + 1);
    },
    setPending: setPendingRerunRun,
  });

  if (settings) {
    const close = () => setSettings(null);
    const leaveFor = (view: ViewMode) => {
      const next = new URLSearchParams(searchParams);
      next.set("view", view);
      setSearchParams(next);
      close();
    };
    return (
      <SettingsFrame
        bar={
          <WorkspaceTopbar
            projectRoot={projectRoot}
            view={null}
            actions={null}
            disabledViews={model !== null && model.nodes.length === 0 ? VIEWS_NEEDING_DATA : undefined}
            onView={leaveFor}
            onHome={() => leaveFor("home")}
            onOpenSettings={close}
            onNewAnalysis={() => {
              close();
              openGenesisWizard();
            }}
          />
        }
      >
        <LlmProviderManager
          projectRoot={projectRoot}
          openAt={settings === "index" ? undefined : settings}
          onBack={close}
        />
      </SettingsFrame>
    );
  }
  if (error !== null && forest === null) {
    return (
      <ErrorBanner
        error={error}
        onRetry={refetch}
        onHome={() => navigate("/?launcher=1")}
      />
    );
  }
  if (loading || forest === null || model === null) return <Loading />;
  if (legacyFocusProbeKey) {
    if (
      legacyFocusProbe?.key !== legacyFocusProbeKey ||
      legacyFocusProbe.loading
    ) {
      return <Loading />;
    }
    if (legacyFocusProbe.kind === "blocked" && focusRunId) {
      return <BlockedRunNotice projectRoot={projectRoot} runId={focusRunId} reason={legacyFocusProbe.reason} />;
    }
  }
  if (forest.legacy && focusRunId) {
    return (
      <LegacyGraphWorkbench
        projectRoot={projectRoot}
        runId={focusRunId}
        onOpenSettings={openSettings}
      />
    );
  }
  if (legacyFocusProbeKey) {
    if (legacyFocusProbe?.kind === "legacy" && focusRunId) {
      return (
        <LegacyGraphWorkbench
          projectRoot={projectRoot}
          runId={focusRunId}
          onOpenSettings={openSettings}
        />
      );
    }
  }
  const draftOnlyRunId =
    model.nodes.find((node) => node.isDraft)?.draftId ?? null;
  const shellRunId =
    resolvedRunId ?? (draftOnlyRunId ? `draft:${draftOnlyRunId}` : null);

  const effectiveActiveRunId =
    activeRunId ??
    forest.heads.find((h) => h.runId === resolvedRunId)?.runId ??
    newestHeadRunId ??
    shellRunId ??
    "";

  const handleRerun = (response: RerunResponseV1, context: RerunArgs["context"]) => {
    const runId = response.run_id;
    setActiveRunId(effectiveActiveRunId);
    const lineage = response.produced_lineage;
    const focus = {
      forest_node_key: null,
      op_node_id: lineage?.produced_op_node_id ?? response.rerun_from.op_node_id,
      node_hash: lineage?.produced_node_hash ?? null,
    };
    pendingRerunFocus.current = focus;
    setRerunReceipt({
      runId, contextFingerprint: context.context_fingerprint, status: "submitted",
      href: runOverviewUrl(projectRoot, runId),
    });
    setPendingRerunRun({runId, attempts: 0, confirmTerminal: true});
    setRailRefreshToken(token => token + 1);
    void refetch();
  };

  const handleRunDeleted = (deletedRunId: string) => {
    const fallbackRunId = forest.heads.find(
      (head) => head.runId !== deletedRunId,
    )?.runId ?? null;
    setActiveRunId((current) =>
      current === deletedRunId ? fallbackRunId : current,
    );
    setRailRefreshToken((token) => token + 1);
    void refetch();
  };

  const handleExecuteDraft = async (draftId: string) => {
    if (runBusyRef.current) return;
    const entry = registry.get(draftId);
    if (!entry) return;
    runBusyRef.current = true;
    setDraftBusy(true);
    dispatchDraft({ type: "executing", draftId });
    try {
      const executionMode =
        entry.draft?.default_execution_mode ??
        entry.validation?.validated_execution_mode ??
        "rerun_child";
      const result = await executePipelineDraft(projectRoot, draftId, {
        validated_draft_hash: entry.validation?.validated_draft_hash ?? entry.draftHash,
        execution_mode: executionMode,
      });
      const provenance = entry.draft?.notebook_provenance;
      if (provenance?.notebook_id && provenance.option_id) {
        void waitForRunTerminal(projectRoot, result.run_id).then((detail) => {
          if (!detail) return;
          return completeNotebookOptionExecution(
            projectRoot,
            provenance.notebook_id,
            provenance.option_id,
            {
              run_id: result.run_id,
            },
          );
        }).catch(() => {
        });
      }
      if (executionMode === "genesis") {
        handleGenesisDraftExecuted(result, draftId);
        return;
      }
      pendingRerunFocus.current = {
        forest_node_key: null,
        op_node_id:
          result.focus.poll?.rerun_from_op_node_id ??
          result.produced_lineage.rerun_from_op_node_id ??
          entry.sourceOpNodeId ??
          "",
        node_hash: null,
      };
      setPendingRerunRun({ runId: result.focus.run_id, draftId, attempts: 0 });
    } catch (e) {
      dispatchDraft({ type: "failed", draftId });
      console.error("draft execute failed", e);
    } finally {
      setDraftBusy(false);
    }
  };

  const handleGenesisDraftExecuted = (
    result: DraftExecutionResult,
    draftId: string,
  ) => {
    setActiveRunId(result.focus.run_id);
    setPendingGenesisRun({
      runId: result.focus.run_id,
      draftId,
      attempts: 0,
    });
    void refetch();
  };

  const newAnalysisDialog = genesisWizardOpen ? (
    <NewAnalysisDialog onClose={closeGenesisWizard}>
      <GenesisWizard
        projectRoot={projectRoot}
        onDraftUpdated={draftHandlers.onGenesisDraftUpdated}
        onDraftValidated={draftHandlers.onGenesisDraftValidated}
        onDraftExecuting={draftId => {
          setGenesisFailure(null);
          draftHandlers.onGenesisDraftExecuting(draftId);
        }}
        runFailure={genesisFailure}
        onDraftFailed={draftHandlers.onGenesisDraftFailed}
        onDataReady={runId => {
          setActiveRunId(runId);
          setGenesisWizardOpen(false);
          const next = new URLSearchParams(searchParams);
          next.delete("genesis");
          next.delete("open_genesis");
          next.set("view", "data");
          setSearchParams(next, { replace: true });
          void refetch();
        }}
        onDraftExecuted={handleGenesisDraftExecuted}
      />
    </NewAnalysisDialog>
  ) : null;

  const notebookActiveRunId = forest.heads.some((head) => head.runId === effectiveActiveRunId)
    ? effectiveActiveRunId
    : null;
  const selectedView = searchParams.get("view");
  const waitForPersistedGenesisDrafts =
    !shellRunId &&
    forest.heads.length === 0 &&
    !draftHandlers.persistedDraftsHydrated &&
    selectedView !== "notebook" && selectedView !== "plans" &&
    selectedView !== "home";
  const body = waitForPersistedGenesisDrafts ? (
    <Loading />
  ) : !shellRunId ? (
    <WorkspaceProjectStart
      projectRoot={projectRoot}
      view={selectedView}
      legacyFamilyCount={forest.familyCount}
      legacyRunCount={forest.familyRunCount}
      onOpenWizard={openGenesisWizard}
      onOpenSettings={openSettings}
      notebookActiveRunId={notebookActiveRunId}
      onMaterializedDraft={(response) => {
        draftHandlers.onForkDraft(response);
        void refetch();
      }}
    />
  ) : (
    <RerunProvider projectRoot={projectRoot} runId={effectiveActiveRunId} onRerun={handleRerun} receipt={rerunReceipt} busy={runBusy} onSubmitting={handleRunSubmitting}>
      <ForestContext.Provider
        value={{
          forest,
          activeRunId: effectiveActiveRunId,
          setActiveRunId,
          refetch: () => void refetch(),
          onRunDeleted: handleRunDeleted,
        }}
      >
        <WorkbenchStateProvider runId={shellRunId} validNodeKeys={validNodeKeys} documentPanelMemory={documentPanelMemory}>
          <DraftActionsProvider
            value={{
              registry,
              busy: runBusy,
              errors: draftHandlers.errors,
              onForkDraft: draftHandlers.onForkDraft,
              onPatch: draftHandlers.onPatch,
              onValidate: draftHandlers.onValidate,
              onExecute: handleExecuteDraft,
              onDiscard: draftHandlers.onDiscard,
              onEnsureLoaded: draftHandlers.onEnsureLoaded,
            }}
          >
            <LineageBridge model={model}>
              <CompareProvider>
                  <ReportWorkspaceProvider projectRoot={projectRoot}>
                    <WorkbenchShell
                      runId={shellRunId}
                      projectRoot={projectRoot}
                      onOpenGenesisWizard={openGenesisWizard}
                      pendingFocusTarget={pendingFocusTarget}
                      onPendingFocusConsumed={() => setPendingFocusTarget(null)}
                      onPendingFocusRetry={() => {
                        setPendingFocusTarget((current) =>
                          current === null
                            ? null
                            : { ...current, attempts: current.attempts + 1 },
                        );
                        void refetch();
                      }}
                      onOpenSettings={openSettings}
                    />
                  </ReportWorkspaceProvider>
              </CompareProvider>
            </LineageBridge>
          </DraftActionsProvider>
        </WorkbenchStateProvider>
      </ForestContext.Provider>
    </RerunProvider>
  );

  return (
    <div className="wb-forest-frame">
      <ProjectRootProvider projectRoot={projectRoot}>
        <RailRefreshContext.Provider value={railRefreshToken}>
          {body}
        </RailRefreshContext.Provider>
        {newAnalysisDialog}
      </ProjectRootProvider>
    </div>
  );
}

function BlockedRunNotice({
  projectRoot,
  runId,
  reason,
}: {
  projectRoot: string;
  runId: string;
  reason?: string;
}) {
  return (
    <div
      data-testid="blocked-run-notice"
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr)",
        placeItems: "center",
        height: "100%",
        minHeight: 0,
        overflow: "auto",
        padding: "clamp(12px, 4vw, 32px)",
        background: "var(--bg-canvas)",
      }}
    >
      <section
        style={{
          maxWidth: 560,
          width: "100%",
          minWidth: 0,
          overflowWrap: "anywhere",
          padding: 24,
          border: "1px solid var(--status-fails-fg)",
          borderRadius: 12,
          background: "var(--bg-card-2)",
        }}
      >
        <h1 style={{ margin: "0 0 8px", fontSize: "var(--text-section)" }}>Analysis blocked</h1>
        <p style={{ margin: "0 0 10px", color: "var(--label-secondary)" }}>
          This analysis was blocked before lineage was recorded.
        </p>
        <p role="status" style={{ margin: 0, color: "var(--label)", fontSize: "var(--text-body)" }}>
          {reason ?? "Check the inputs and start a new analysis. No analysis steps were recorded."}
        </p>
        <p className="identifier" style={{ margin: "14px 0 0", fontSize: "var(--text-small)", color: "var(--label-tertiary)" }}>
          {projectRoot} · {runId}
        </p>
      </section>
    </div>
  );
}

