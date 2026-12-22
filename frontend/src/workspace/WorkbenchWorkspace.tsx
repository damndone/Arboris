import { PanelHost, type PanelHostActiveKind } from "../workbench/PanelHost";
import { lazy, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useCompareOptional } from "../lineage/compare/CompareContext";
import { useAgentSurfaceOptional } from "../workbench/agent/AgentSurfaceContext";
import { OptionalAgent } from "../workbench/lazyViews";
import { loadNavigationApi, useAgentNavigationOptional } from "../workbench/agent/agentNavigation";
import { LogsPanel } from "../workbench/panels/LogsPanel";
import { GraphView } from "../workbench/views/GraphView";
import { GraphAutoFitContext } from "../lineage/graph/AutoFitOnResize";
import { useLineage } from "../lineage/LineageContext";
import { DetailSlotsContext, type DetailSlots } from "../lineage/detail/detailSlots";
import type { HeadSetNode } from "../lineage/api/graphViewTypes";
import { useForest } from "../workbench/ForestContext";
import { ownerRunOf } from "../workbench/agent/focus";
import { ModelResultView } from "./result/ModelResultView";
import { StageIndex } from "./result/StageIndex";
import { modelIdOf } from "./result/resultModel";
import { WorkbenchMain } from "../workbench/WorkbenchMain";
import { useWorkbench } from "../workbench/WorkbenchStateProvider";
import { rootToSlug } from "../workbench/projectSlug";
import { RunsTable } from "./RunsTable";
import { MapTree } from "./MapTree";
import { DeferredMap } from "./DeferredMap";
import { StageHost } from "./StageHost";
import { WorkspaceBottomPanel, type BottomTab } from "./WorkspaceBottomPanel";
import { WorkspaceShell, type MapPresentation } from "./WorkspaceShell";
import { OperationsPanel, type AnalysisReplay, type AnalysisTarget } from "../manual/OperationsPanel";
import { TimelinePanel, timelineSummary, useTimeline } from "./TimelinePanel";
import { WorkspaceTopbar } from "./WorkspaceTopbar";
import { openDedicated } from "./dedicatedOperations";
import { stageIsOpen } from "./layoutModel";
import { WorkspaceCommandsContext, type WorkspaceCommands } from "./workspaceCommands";

export interface WorkbenchWorkspaceProps {
  runId: string;
  projectRoot: string;
  /** Open-item tabs for the Analysis stage (the shared detail tabs). */
  stageTabs: ReactNode;
  /** The active docked item: node details or report review; null when none. */
  stagePanel: ReactNode | null;
  stagePanelKind: PanelHostActiveKind;
  reportFocusRequest: number;
  newAnalysis?: { label: string; open: () => void };
  onOpenSettings: () => void;
  /** Floating panels, dialogs and palettes that sit above any layout. */
  overlays: ReactNode;
}

const AgentPanel = lazy(() => import("../workbench/agent/AgentPanel").then(m => ({ default: m.AgentPanel })));
const AgentColumnComposer = lazy(() => import("./agent/AgentColumnComposer").then(m => ({ default: m.AgentColumnComposer })));
const AiActivityPanel = lazy(() => import("../workbench/panels/AiActivityPanel").then(m => ({ default: m.AiActivityPanel })));

const STAGE_HIDDEN_SECTIONS: ReadonlySet<string> = new Set(["askAi", "analysisLoop"]);

export function WorkbenchWorkspace({
  runId,
  projectRoot,
  stageTabs,
  stagePanel,
  stagePanelKind,
  reportFocusRequest,
  newAnalysis,
  onOpenSettings,
  overlays,
}: WorkbenchWorkspaceProps) {
  const { state, dispatch } = useWorkbench();
  const compare = useCompareOptional();
  const surface = useAgentSurfaceOptional();
  const agentAvailable = Boolean(surface);
  const [params] = useSearchParams();
  const linkedSession = params.get("agent_session");
  const openAgentNavigation = useAgentNavigationOptional();
  const [operationError, setOperationError] = useState<string | null>(null);
  const { model } = useLineage();
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisSearch, setAnalysisSearch] = useState("");
  const [analysisReplay, setAnalysisReplay] = useState<AnalysisReplay>();
  const [analysisTarget, setAnalysisTarget] = useState<AnalysisTarget | null>();
  const forest = useForest();
  const selectedNode = forest?.forest.nodes.find(node => node.nodeKey === state.selectedKey);
  const agentHandle = useRef<{ show(): void } | null>(null);
  useEffect(() => {
    if (linkedSession && linkedSession === surface?.sessionId) agentHandle.current?.show();
  }, [linkedSession, surface?.sessionId]);
  const commands = useMemo<WorkspaceCommands>(() => ({
    analyze: (search = "", replay) => {
      let target: AnalysisTarget | null | undefined;
      if (!replay && state.selectedKey) {
        const node = forest ? selectedNode : model.nodes.find(item => item.nodeKey === state.selectedKey);
        const owner = node && (forest ? ownerRunOf(node as HeadSetNode, forest.forest, forest.activeRunId) : runId);
        const nodeId = node && (forest ? (node as HeadSetNode).opNodeId : node.id);
        target = node && owner && nodeId && !node.isDraft
          ? node.kind === "dataset_stage" || node.kind === "dataset"
            ? { kind: "dataset_node", run_id: owner, node_id: nodeId }
            : node.kind === "model" ? { kind: "model_node", run_id: owner, node_id: nodeId } : null
          : null;
      }
      setAnalysisSearch(search);
      setAnalysisReplay(replay);
      setAnalysisTarget(target);
      setOperationError(null);
      setAnalyzing(true);
    },
    showAgent: () => agentHandle.current?.show(),
    dedicated: (op, target) => {
      setOperationError(null);
      return openDedicated(op, target, {
        focus: chosen => {
          if (!("run_id" in chosen)) return;
          if (!forest && chosen.run_id !== runId) throw new Error("Open the selected run before continuing.");
          if ("node_id" in chosen) {
            const node = forest
              ? forest.forest.nodes.find(n => n.runs.includes(chosen.run_id) && n.opNodeId === chosen.node_id)
              : model.nodes.find(n => n.id === chosen.node_id);
            if (!node) throw new Error("The selected step is unavailable. Refresh the graph and select it again.");
            dispatch.selectByCanvasClick(node.nodeKey);
          }
          forest?.setActiveRunId(chosen.run_id);
        },
        setView: dispatch.setView,
        openNewAnalysis: newAnalysis?.open,
        openAnalyze: chosen => {
          commands.analyze();
          if (chosen) setAnalysisTarget(chosen);
        },
        closeAnalyze: () => setAnalyzing(false),
        proposeFork: async chosen => {
          if (!agentAvailable || !openAgentNavigation) throw new Error("The Agent is not available in this view.");
          const { createAgentForkProposal } = await loadNavigationApi();
          const result = await createAgentForkProposal(projectRoot, {
            source_run_id: chosen.run_id,
            source_node_ref: chosen.node_id,
            active_head_run_id: chosen.run_id,
          });
          if (!openAgentNavigation(result.navigation)) throw new Error("Open the saved proposal from Agent history.");
          commands.showAgent();
        },
      });
    },
  }), [agentAvailable, dispatch, forest, model.nodes, newAnalysis?.open, openAgentNavigation, projectRoot, runId, selectedNode, state.selectedKey]);
  const timelineRun = selectedNode && forest ? ownerRunOf(selectedNode, forest.forest, forest.activeRunId) : forest?.activeRunId;
  const timeline = useTimeline(projectRoot, timelineRun ?? runId);
  const navigate = useNavigate();
  const detailSlots: DetailSlots = {
    hiddenSections: STAGE_HIDDEN_SECTIONS,
    lead: (node) => {
      if (!modelIdOf(node)) return <StageIndex key={node.id} />;
      const owner = forest && "runs" in node
        ? ownerRunOf(node as HeadSetNode, forest.forest, forest.activeRunId) ?? runId
        : runId;
      return (
        <>
          <StageIndex key={node.id} />
          <ModelResultView key={`${owner}:${node.id}`} projectRoot={projectRoot} runId={owner} node={node} onRefresh={() => {
              forest?.refetch?.();
              timeline.refresh();
            }}
          />
        </>
      );
    },
  };
  const [stageFolded, setStageFolded] = useState(false);
  useEffect(() => setStageFolded(false), [state.selectedKey]);
  const lastSelected = useRef(state.selectedKey);
  useEffect(() => {
    if (state.selectedKey !== lastSelected.current && state.selectedKey && state.view === "home") dispatch.setView("graph");
    lastSelected.current = state.selectedKey;
  }, [state.selectedKey, state.view, dispatch]);

  const topbarFor = (controls?: Parameters<Parameters<typeof WorkspaceShell>[0]["topbar"]>[0]) => (
    <WorkspaceTopbar
      projectRoot={projectRoot}
      view={state.view}
      controls={controls}
      actions={
        <button
          type="button"
          className="ws-button"
          disabled={runId.startsWith("draft:")}
          title={runId.startsWith("draft:") ? "Run the new analysis first" : undefined}
          onClick={() => commands.analyze()}
        >
          Add step
        </button>
      }
      newAnalysisLabel={newAnalysis?.label}
      onView={view => {setAnalyzing(false);dispatch.setView(view);}}
      onHome={() => {setAnalyzing(false);dispatch.setView("home");}}
      onOpenSettings={onOpenSettings}
      onNewAnalysis={newAnalysis?.open}
    />
  );
  const models = (forest?.forest.nodes ?? [])
    .filter((n) => n.kind === "model")
    .flatMap((n) => n.runs.map((owner) => ({ runId: owner, nodeId: n.opNodeId, label: n.title })));
  const refresh = () => {
    forest?.refetch?.();
    timeline.refresh();
  };
  const operationPanel = (
    <>
      {operationError && <p role="alert">{operationError}</p>}
      <OperationsPanel
        projectRoot={projectRoot}
        runId={runId}
        initialSearch={analysisSearch}
        initialTarget={analysisTarget}
        replay={analysisReplay}
        models={models}
        onClose={() => setAnalyzing(false)}
        onRefresh={refresh}
        onOpenRun={(owner, nodeId) => {
          if (nodeId.startsWith("native-result:")) {
            const node = forest?.forest.nodes.find((item) => item.opNodeId === nodeId && item.runs.includes(owner));
            if (!node) {
              forest?.refetch?.();
              setOperationError("The saved result is not in the graph yet. Try Open result again or use View saved result.");
              return;
            }
            dispatch.selectByCanvasClick(node.nodeKey);
            dispatch.setView("graph");
          } else {
            dispatch.setView("table");
          }
          forest?.setActiveRunId(owner);
          setOperationError(null);
          setAnalyzing(false);
        }}
        onDedicated={commands.dedicated}
      />
    </>
  );
  const main = (
    <WorkbenchMain
      projectRoot={projectRoot}
      reportFocusRequest={reportFocusRequest}
      onOpenSettings={onOpenSettings}
      onOpenProject={(root) => navigate(`/p/${rootToSlug(root)}/graph`)}
    />
  );

  const home = state.view === "home";
  const foldState = useState<Set<string>>(() => new Set());
  const analysis = state.view === "graph";
  const documentPanelKind = stagePanelKind === "report-review" && state.view !== "report" ? null : stagePanelKind;
  const hasOpenItem = stagePanel !== null;
  const stageOpen = stageIsOpen({ analyzing, analysisView: analysis, hasOpenItem, folded: stageFolded });
  const bottomTabs: BottomTab[] = [
    { id: "timeline", label: "Timeline", render: () => <TimelinePanel value={timeline.value} error={timeline.error} onRefresh={timeline.refresh}/> },
    { id: "runs", label: "Runs", render: () => <RunsTable projectRoot={projectRoot} /> },
    { id: "logs", label: "Logs", render: () => <LogsPanel runId={runId} projectRoot={projectRoot} /> },
  ];
  if (agentAvailable) bottomTabs.push({
    id: "activity", label: "Activity",
    render: () => <OptionalAgent><AiActivityPanel runId={runId} projectRoot={projectRoot} /></OptionalAgent>,
  });
  const map = (presentation: MapPresentation) => (
    <>
      <DeferredMap visible={presentation === "graph" && (model.nodes.length > 0 || model.legacy)}>
        <GraphAutoFitContext.Provider value={true}>
          <GraphView />
        </GraphAutoFitContext.Provider>
      </DeferredMap>
      {presentation === "tree" && (
        <MapTree foldState={foldState} nodes={model.nodes} edges={model.edges} selectedKey={state.selectedKey} onSelect={key => { if (!compare?.handleCanvasSelect(key)) dispatch.selectByCanvasClick(key); }} />
      )}
      {analysis && hasOpenItem && stageFolded && (
        <button type="button" className="ws-button ws-map__reopen" onClick={() => setStageFolded(false)}>
          Show details
        </button>
      )}
    </>
  );

  return (
    <WorkspaceCommandsContext.Provider value={commands}>
      <WorkspaceShell
        projectRoot={projectRoot}
        view={state.view}
        topbar={(controls) => topbarFor(home ? undefined : controls)}
        stageOpen={home || stageOpen}
        map={map}
        stage={
          analyzing ? operationPanel : home ? main : analysis ? (
            <DetailSlotsContext.Provider value={detailSlots}>
              <StageHost tabs={stageTabs} panel={stagePanel} onFold={() => setStageFolded(true)} />
            </DetailSlotsContext.Provider>
          ) : (
            <div className="ws-document-inspector">
              <div className="ws-document-inspector__main">{main}</div>
              <PanelHost
                projectRoot={projectRoot}
                activeKind={documentPanelKind}
                tabs={stageTabs}
                collapsed={state.documentPanelCollapsed}
                onCollapsedChange={dispatch.setDocumentPanelCollapsed}
                showCollapseControl
                nodePanel={documentPanelKind === "node" ? stagePanel : null}
                reportPanel={documentPanelKind === "report-review" ? stagePanel : null}
                collapseLabel={documentPanelKind === "report-review" ? "report review" : "node panel"}
              />
            </div>
          )
        }
        agent={agentAvailable ? <OptionalAgent>
          <AgentPanel runId={runId} projectRoot={projectRoot} composer={<AgentColumnComposer />} compactHeader />
        </OptionalAgent> : null}
        bottom={<WorkspaceBottomPanel projectRoot={projectRoot} tabs={bottomTabs} summary={timelineSummary(timeline.value)} />}
        agentHandle={agentHandle}
      />
      {overlays}
    </WorkspaceCommandsContext.Provider>
  );
}
