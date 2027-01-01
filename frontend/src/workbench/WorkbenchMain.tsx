// frontend/src/workbench/WorkbenchMain.tsx
//
// V1.5.2 P3 — workbench main area. Renders exactly one view based on
// `useWorkbench().state.view`. The switch is the only place that
// mounts/unmounts views — so leaving a view always unmounts its local
// state (expandedGroups, viewport overrides). This is intentional;
// per-view sessionStorage hooks (useSessionByRunId) restore the
// important pieces on remount.

import { useWorkbench } from "./WorkbenchStateProvider";
import { GraphView } from "./views/GraphView";
import { WorkbenchHomeView } from "./views/WorkbenchHomeView";
import { DataView, LazyView, ComparePlansView, PipelineView, ReportView, TableView } from "./lazyViews";
import { useForest } from "./ForestContext";
import type { OpenSettings } from "../settings/settingsSection";

export function WorkbenchMain({
  projectRoot,
  onOpenSettings,
  onOpenProject,
  reportFocusRequest = 0,
}: {
  projectRoot: string;
  onOpenSettings?: OpenSettings;
  onOpenProject?: (root: string) => void;
  reportFocusRequest?: number;
}) {
  const { state } = useWorkbench();
  const forest = useForest();
  const notebookActiveRunId = forest?.forest.heads.some(
    (head) => head.runId === forest.activeRunId,
  )
    ? forest.activeRunId
    : null;
  return (
    <div
      data-testid="workbench-main"
      data-view={state.view}
      style={{
        flex: 1,
        minHeight: 0,
        minWidth: 0,
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
      }}
    >
      {state.view === "home" && (
        <WorkbenchHomeView
          projectRoot={projectRoot}
          onOpenSettings={onOpenSettings}
          onOpenProject={onOpenProject}
        />
      )}
      {state.view === "graph" && <GraphView />}
      <LazyView>
        {state.view === "data" && <DataView projectRoot={projectRoot} />}
        {state.view === "table" && <TableView projectRoot={projectRoot} />}
        {state.view === "pipeline" && <PipelineView />}
        {state.view === "report" && <ReportView projectRoot={projectRoot} focusRequest={reportFocusRequest} />}
        {state.view === "plans" && (
          <ComparePlansView
            projectRoot={projectRoot}
            activeRunId={notebookActiveRunId}
            onOpenMemorySettings={onOpenSettings ? () => onOpenSettings("memory") : undefined}
          />
        )}
      </LazyView>
    </div>
  );
}
