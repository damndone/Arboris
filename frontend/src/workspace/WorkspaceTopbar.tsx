// v1.9.0 — the workspace top bar (design spec §8.3.1).
// Left: map toggle, home, project. Middle: views in working order.
// Right: layout switch, search, new analysis, analysis actions, settings.

import type { ReactNode } from "react";
import type { ViewMode } from "../workbench/state/urlSchema";
import { ProjectSwitcher } from "../workbench/WorkbenchTopbar";
import { useLeaveSettings } from "../settings/unsavedChanges";
import { ThemeToggle } from "../theme";
import type { LayoutControls } from "./WorkspaceShell";
import { BrandIcon, LineageIcon, PlusIcon, ResultsIcon, SearchIcon, SettingsIcon, SidebarIcon } from "./icons";
import "./workspaceTopbar.css";
import { Segmented } from "../theme/Segmented";

export const WORKSPACE_VIEWS: ReadonlyArray<{ id: ViewMode; label: string }> = [
  { id: "home", label: "Home" },
  { id: "data", label: "Data" },
  { id: "graph", label: "Analysis" },
  { id: "table", label: "Tables" },
  { id: "report", label: "Report" },
  { id: "plans", label: "Plans" },
];

export interface WorkspaceTopbarProps {
  projectRoot: string;
  /** Null while Settings is open: no view is chosen and there is no map to search. */
  view: ViewMode | null;
  /** Absent on project home, which has no map, stage or layout. */
  controls?: LayoutControls;
  /** Analysis-level actions (Rerun) from the shared action registry. */
  actions: ReactNode;
  newAnalysisLabel?: string;
  /** Views that cannot open yet, with the reason shown as their tooltip. */
  disabledViews?: Partial<Record<ViewMode, string>>;
  onView: (view: ViewMode) => void;
  onHome: () => void;
  onOpenSettings: () => void;
  onNewAnalysis?: () => void;
}

/** The node search listens for this; ⌘K opens the same palette. */
export const OPEN_SEARCH_EVENT = "workbench:open-search";

function openSearch() {
  window.dispatchEvent(new Event(OPEN_SEARCH_EVENT));
}

export function WorkspaceTopbar({
  projectRoot,
  view,
  controls,
  actions,
  newAnalysisLabel = "New analysis",
  disabledViews = {},
  onView,
  onHome,
  onOpenSettings,
  onNewAnalysis,
}: WorkspaceTopbarProps) {
  const leave = useLeaveSettings();
  return (
    <div className="ws-topbar__row" data-testid="workspace-topbar">
      <div className="ws-topbar__start">
        <span className="ws-topbar__brand ws-topbar__brand--static">
          <BrandIcon />
          <span className="ws-topbar__wordmark ws-topbar__brand-name">Arboris</span>
        </span>
        <span className="ws-topbar__rule" aria-hidden="true" />
        <ProjectSwitcher projectRoot={projectRoot} />
        {/* After the project, so the logo and project never move when the
            map toggle comes and goes (user review 3). */}
        {controls?.mapFoldable && (
          <button
            type="button"
            className="ws-icon-button"
            aria-label={controls.mapHidden ? "Show the map" : "Hide the map"}
            aria-pressed={!controls.mapHidden}
            title={controls.mapHidden ? "Show the map of steps" : "Hide the map of steps"}
            onClick={controls.toggleMap}
          >
            <SidebarIcon />
          </button>
        )}
      </div>

      <Segmented className="ws-topbar__views" role="tablist" aria-label="View">
        {WORKSPACE_VIEWS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={view === item.id}
            aria-disabled={disabledViews[item.id] ? true : undefined}
            title={disabledViews[item.id]}
            data-testid={`workspace-view-${item.id}`}
            onClick={() => {
              if (!disabledViews[item.id]) leave(() => onView(item.id));
            }}
          >
            {item.label}
          </button>
        ))}
      </Segmented>

      <div className="ws-topbar__end">
        {controls && (
        <Segmented role="group" aria-label="Layout">
          <button
            type="button"
            data-icon=""
            aria-pressed={controls.layout === "results"}
            title="Results first (⌘\)"
            onClick={() => controls.setLayout("results")}
          >
            <ResultsIcon />
            <span className="ws-visually-hidden">Results first</span>
          </button>
          <button
            type="button"
            data-icon=""
            aria-pressed={controls.layout === "lineage"}
            title="Lineage first (⌘\)"
            onClick={() => controls.setLayout("lineage")}
          >
            <LineageIcon />
            <span className="ws-visually-hidden">Lineage first</span>
          </button>
        </Segmented>
        )}
        {view !== null && (
          <button type="button" className="ws-icon-button" aria-label="Search (⌘K)" title="Search (⌘K)" onClick={openSearch}>
            <SearchIcon />
          </button>
        )}
        {onNewAnalysis && (
          <button
            type="button"
            className="ws-button ws-button--primary"
            title="Import data and set up a model in this project"
            onClick={() => leave(onNewAnalysis)}
          >
            <PlusIcon />
            <span className="ws-topbar__new-label">{newAnalysisLabel}</span>
          </button>
        )}
        {actions}
        {/* The user asked to keep the light / Auto / dark switch in the bar (review 2). */}
        <ThemeToggle />
        <button type="button" className="ws-icon-button" aria-label="Settings" aria-pressed={view === null} title={view === null ? "Close settings" : "Settings"} onClick={() => leave(() => onOpenSettings())}>
          <SettingsIcon />
        </button>
      </div>
    </div>
  );
}
