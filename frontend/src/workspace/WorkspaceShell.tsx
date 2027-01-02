
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type MutableRefObject, type PointerEvent, type ReactNode } from "react";
import type { ViewMode } from "../workbench/state/urlSchema";
import {
  MIN_AGENT_WIDTH,
  MIN_INSPECTOR_WIDTH,
  WIDE_VIEWS,
  columnSpec,
  effectiveLayout,
  inspectorWidthFor,
  mapPresentation,
  mapWidthFor,
  readAgentMode,
  readAgentWidth,
  readInspectorWidth,
  readLayout,
  releaseDivider,
  writeAgentMode,
  writeAgentWidth,
  writeInspectorWidth,
  writeLayout,
  type AgentMode,
  type Layout,
} from "./layoutModel";
import { AgentWindow } from "./AgentWindow";
import "./workspace.css";
import "./agentColumn.css";

export interface LayoutControls {
  /** The layout the user chose for this project. */
  layout: Layout;
  /** The layout on screen (wide views borrow the wide stage). */
  effective: Layout;
  setLayout: (next: Layout) => void;
  toggleLayout: () => void;
  agentOpen: boolean;
  toggleAgent: () => void;
  /** Whether a map column can be folded right now (stage open, results first or a wide view). */
  mapFoldable: boolean;
  mapHidden: boolean;
  toggleMap: () => void;
}

export type MapPresentation = ReturnType<typeof mapPresentation>;

export interface WorkspaceShellProps {
  projectRoot: string;
  view: ViewMode;
  topbar: (controls: LayoutControls) => ReactNode;
  /** Whether the stage shows. Wide views always show it; Analysis shows it when something is open. */
  stageOpen: boolean;
  /** The map region; a narrow column gets the tree, a wide map the full graph. */
  map: (presentation: MapPresentation) => ReactNode;
  stage: ReactNode;
  agent: ReactNode;
  bottom: ReactNode;
  /** Filled with the Agent's controls so the workspace can bring it forward. */
  agentHandle?: MutableRefObject<{ show(): void } | null>;
}

const DEFAULT_WIDTH = 1512;

function windowWidth(): number {
  return typeof window === "undefined" ? DEFAULT_WIDTH : window.innerWidth || DEFAULT_WIDTH;
}

function useShellWidth(ref: React.RefObject<HTMLDivElement>): number {
  const [width, setWidth] = useState(windowWidth);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return undefined;
    const measure = () => setWidth(element.getBoundingClientRect().width || windowWidth());
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

/** Opening another view, or the Agent arriving, sets the columns at once: easing them would lay the new page out again on every frame. */
function useColumnsAtOnce(ref: React.RefObject<HTMLDivElement>, arrangement: string) {
  useLayoutEffect(() => {
    const shell = ref.current;
    if (!shell) return;
    shell.style.transition = "none";
    shell.getBoundingClientRect();
    shell.style.transition = "";
  }, [ref, arrangement]);
}

type DragState = { pointerId: number; startX: number; startWidth: number };

const DIVIDER_STEP = 24;

export function WorkspaceShell({ projectRoot, view, topbar, stageOpen, map, stage, agent, bottom, agentHandle }: WorkspaceShellProps) {
  const shellRef = useRef<HTMLDivElement>(null);
  const shellWidth = useShellWidth(shellRef);
  const baseSpec = columnSpec(shellWidth);
  const narrow = shellWidth < baseSpec.map + MIN_INSPECTOR_WIDTH + MIN_AGENT_WIDTH;
  const [layout, setLayoutState] = useState<Layout>(() => readLayout(projectRoot));
  const [preferredMode, setAgentMode] = useState<AgentMode>(readAgentMode);
  const [floatingOpen, setFloatingOpen] = useState(false);
  const [narrowMapOpen, setNarrowMapOpen] = useState(false);
  const available = agent != null;
  const home = view === "home";
  useColumnsAtOnce(shellRef, `${view} ${available}`);
  const agentMode = !available ? "bubble" : narrow ? (floatingOpen ? "floating" : "bubble") : preferredMode;
  const [agentSize, setAgentSizeState] = useState(readAgentWidth);
  const [inspectorSize, setInspectorSize] = useState(readInspectorWidth);
  const lastOpenMode = useRef<AgentMode>(preferredMode === "bubble" ? "floating" : preferredMode);
  const agentOpen = agentMode !== "bubble";
  const setMode = useCallback((mode: AgentMode) => {
    if (narrow) {
      setFloatingOpen(mode !== "bubble");
      return;
    }
    if (mode !== "bubble") lastOpenMode.current = mode;
    setAgentMode(mode);
    writeAgentMode(mode);
  }, [narrow]);
  const setAgentSize = useCallback((width: number) => {
    setAgentSizeState(width);
    writeAgentWidth(width);
  }, []);
  useEffect(() => {
    if (!agentHandle || !available) return;
    agentHandle.current = { show: () => agentMode === "bubble" && setMode(lastOpenMode.current) };
    return () => { agentHandle.current = null; };
  }, [agentHandle, agentMode, available, setMode]);
  const [analysisMapHidden, setAnalysisMapHidden] = useState(false);
  const [wideMapHidden, setWideMapHidden] = useState(true);
  const [dragWidth, setDragWidth] = useState<number | null>(null);
  const drag = useRef<DragState | null>(null);

  useEffect(() => setLayoutState(readLayout(projectRoot)), [projectRoot]);

  const setLayout = useCallback((next: Layout) => {
    setLayoutState(next);
    setAnalysisMapHidden(false);
    writeLayout(projectRoot, next);
  }, [projectRoot]);
  const toggleLayout = useCallback(() => setLayout(layout === "results" ? "lineage" : "results"), [layout, setLayout]);
  const toggleAgent = useCallback(() => setMode(agentMode === "bubble" ? lastOpenMode.current : "bubble"), [agentMode, setMode]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return;
      if (!home && event.key === "\\") {
        event.preventDefault();
        toggleLayout();
      } else if (available && event.key === ".") {
        event.preventDefault();
        toggleAgent();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [available, home, toggleAgent, toggleLayout]);

  const effective = home ? "results" : effectiveLayout(layout, view);
  const wideView = home || WIDE_VIEWS.has(view);
  const mapHidden = home || (narrow ? stageOpen && !narrowMapOpen : wideView ? wideMapHidden : analysisMapHidden);
  const dockMax = Math.max(180, Math.min(720, shellWidth - (mapHidden ? 0 : baseSpec.map) - (stageOpen ? 240 : 0)));
  const dockedAgent = Math.min(agentSize, dockMax);
  const besideAgent = Math.max(baseSpec.map, shellWidth - (agentMode === "docked" ? dockedAgent : 0));
  const spec = { ...baseSpec, inspector: inspectorWidthFor(inspectorSize, baseSpec, besideAgent), agent: dockedAgent, rail: 0 };
  const toggleMap = () => {
    if (narrow) setNarrowMapOpen(!narrowMapOpen);
    else if (wideView) setWideMapHidden(!wideMapHidden);
    else setAnalysisMapHidden(!analysisMapHidden);
  };
  const regions = { layout: effective, stageOpen, mapHidden, agentOpen: agentMode === "docked" };
  const widestMap = Math.max(spec.map, besideAgent - MIN_INSPECTOR_WIDTH);
  const targetMap = mapWidthFor(regions, shellWidth, spec);
  const presentation = narrow && mapHidden ? "none" : mapPresentation(regions);
  const mapFoldable = !home && (wideView || (stageOpen && (narrow || effective === "results")));
  const controls: LayoutControls = { layout, effective, setLayout, toggleLayout, agentOpen, toggleAgent, mapFoldable, mapHidden, toggleMap };

  const placeDivider = (mapWidth: number) => {
    const next = releaseDivider(mapWidth, spec.map, widestMap);
    if (next === "lineage") {
      const inspector = besideAgent - Math.min(widestMap, mapWidth);
      setInspectorSize(inspector);
      writeInspectorWidth(inspector);
    }
    if (next !== layout) setLayout(next);
  };
  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture?.(event.pointerId);
    drag.current = { pointerId: event.pointerId, startX: event.clientX, startWidth: targetMap };
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    setDragWidth(Math.min(widestMap, Math.max(spec.map * 0.75, state.startWidth + event.clientX - state.startX)));
  };
  const onPointerEnd = (event: PointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    drag.current = null;
    if (dragWidth !== null) placeDivider(dragWidth);
    setDragWidth(null);
  };

  const style = {
    "--ws-map": `${narrow ? 0 : dragWidth ?? targetMap}px`,
    "--ws-agent": `${agentMode === "docked" ? spec.agent : 0}px`,
  } as CSSProperties;

  return (
    <div
      ref={shellRef}
      data-testid="workspace-shell"
      data-narrow={narrow}
      data-layout={effective}
      data-agent={agentOpen ? "open" : "folded"}
      data-stage={stageOpen ? "open" : "closed"}
      data-map={presentation}
      className={`ws-shell${dragWidth !== null ? " ws-shell--dragging" : ""}`}
      style={style}
    >
      <header className="ws-topbar" role="banner">{topbar(controls)}</header>
      <nav className="ws-map" aria-label="Map" hidden={presentation === "none" && dragWidth === null}>
        {map(dragWidth !== null ? "graph" : presentation)}
      </nav>
      {stageOpen && !wideView && !narrow && (
        <div
          className="ws-divider"
          role="separator"
          tabIndex={0}
          aria-orientation="vertical"
          aria-label="Map width: drag, or use the arrow keys"
          title="Drag to resize. Double-click to switch the layout."
          aria-valuemin={spec.map}
          aria-valuemax={widestMap}
          aria-valuenow={Math.round(dragWidth ?? targetMap)}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
          onDoubleClick={toggleLayout}
          onKeyDown={(event) => {
            if (event.key === "ArrowLeft") placeDivider(targetMap - DIVIDER_STEP);
            else if (event.key === "ArrowRight" && effective === "results") setLayout("lineage");
            else if (event.key === "ArrowRight") placeDivider(targetMap + DIVIDER_STEP);
            else if (event.key === "Enter" || event.key === " ") toggleLayout();
            else return;
            event.preventDefault();
          }}
        />
      )}
      <main className={home ? "ws-page__body" : "ws-stage"} aria-label={home ? "Project home" : "Stage"}
        data-testid={home ? "workspace-home" : undefined} hidden={!stageOpen}>
        {home ? stage : <div className="ws-stage__surface">{stage}</div>}
      </main>
      {available && <AgentWindow mode={agentMode} setMode={setMode} canDock={!narrow} width={agentMode === "docked" ? spec.agent : agentSize}
        maxWidth={agentMode === "docked" ? dockMax : 720} setWidth={setAgentSize} shellRef={shellRef}>{agent}</AgentWindow>}
      {!home && <section className="ws-bottom" aria-label="Bottom panel">{bottom}</section>}
    </div>
  );
}
