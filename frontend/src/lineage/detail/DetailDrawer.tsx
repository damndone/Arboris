// frontend/src/lineage/detail/DetailDrawer.tsx
//
// V1.5.0 DetailDrawer (Step 6, T6.2).
//
// Renders the dialog chrome (DetailHeader — always, per spec §8.2) followed
// by the registered sections in `order` after each one's `shouldRender(node)`
// filter. The dialog's accessibility skeleton (role + aria-labelledby) is
// invariant — section changes never touch it.
//
// Node resolution:
//   - If `node` prop is provided, use it directly.
//   - Otherwise, read selectedKey from LineageContext and look up the
//     matching GraphViewNode in model.nodes. If neither yields a node,
//     the drawer renders nothing (caller is expected to gate the mount).
//
// Spec §8.2.

import { useCallback, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { DetailNavigationContext, DetailSlotsContext, type DetailGroup } from "./detailSlots";
import { DetailHeader, DETAIL_HEADER_TITLE_ID } from "../header/DetailHeader";
import { useLineage } from "../LineageContext";
import type { GraphViewNode } from "../api/graphViewTypes";
import { DetailDrawerTabs } from "./DetailDrawerTabs";
import { NodeOperationContextProvider } from "./NodeOperationContextProvider";
import { sectionRegistry } from "./sections/sectionRegistry";
import { Segmented } from "../../theme/Segmented";

interface DetailDrawerProps {
  /** Optional explicit node; falls back to LineageContext's selectedKey. */
  node?: GraphViewNode;
  onClose: () => void;
  /** Explicit project root for actions that create drafts from slug routes. */
  projectRoot?: string;
  /**
   * Forwarded to DetailHeader. When set, the header mounts NodeActionMenu
   * and uses this callback for the "View Raw JSON" item. Wired by
   * GraphWorkbench to open RawJsonModal.
   */
  onShowJson?: () => void;
  /** The shell can render the shared workspace tab strip above this panel. */
  showTabs?: boolean;
  /** Use the shell-owned PanelHost width/resizer instead of drawer chrome. */
  embedded?: boolean;
  /** Shared Workbench window controls rendered in the node header toolbar. */
  windowControls?: ReactNode;
  /** Optional drag handle rendered when the node drawer is floating. */
  windowDragHandle?: ReactNode;
  /** Keep the node header visible while hiding the detail body in a floating panel. */
  collapsed?: boolean;
}

const NO_GROUPS: readonly DetailGroup[] = [];

const MIN_DRAWER_WIDTH = 320;
const DEFAULT_DRAWER_WIDTH = 460;
const MAX_DRAWER_WIDTH = 720;

function clampDrawerWidth(width: number): number {
  if (!Number.isFinite(width)) return DEFAULT_DRAWER_WIDTH;
  return Math.min(MAX_DRAWER_WIDTH, Math.max(MIN_DRAWER_WIDTH, Math.round(width)));
}

function readDrawerWidth(storageKey: string): number {
  const raw = sessionStorage.getItem(storageKey);
  return raw === null ? DEFAULT_DRAWER_WIDTH : clampDrawerWidth(Number(raw));
}

export function DetailDrawer({
  node: nodeProp,
  onClose,
  projectRoot,
  onShowJson,
  showTabs = true,
  embedded = false,
  windowControls,
  windowDragHandle,
  collapsed = false,
}: DetailDrawerProps) {
  const {
    model,
    selectedKey,
    tabs = [],
    activeTabId = selectedKey,
    setActiveTab,
    closeTab,
    lastEvictedTabId,
  } = useLineage();

  // Either the caller passes a node, or we resolve it from context.
  const resolved: GraphViewNode | null = useMemo(() => {
    if (nodeProp) return nodeProp;
    if (selectedKey === null) return null;
    return model.nodes.find((n) => n.id === selectedKey) ?? null;
  }, [nodeProp, model.nodes, selectedKey]);

  const slots = useContext(DetailSlotsContext);
  // Pre-sort once so registry insertion order doesn't matter at runtime.
  const visibleSections = useMemo(() => {
    if (resolved === null) return [];
    return sectionRegistry
      .filter((s) => s.shouldRender(resolved) && !slots.hiddenSections?.has(s.id))
      .sort((a, b) => a.order - b.order);
  }, [resolved, slots.hiddenSections]);

  const groups = resolved ? slots.groups?.(resolved) ?? NO_GROUPS : NO_GROUPS;
  const [openGroups, setOpenGroups] = useState<Record<string, string>>({});
  const [revealed, setRevealed] = useState<{ section: string } | null>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const kind = resolved?.kind ?? "";
  const named = new Set(groups.flatMap((group) => group.sections));
  const sectionsOf = (group: DetailGroup, index: number) =>
    visibleSections.filter((section) => section.id !== "trust" && (group.sections.includes(section.id) || (index === 0 && !named.has(section.id))))
      .sort((a, b) => group.sections.indexOf(a.id) - group.sections.indexOf(b.id));
  const shownGroups = groups.filter((group, index) => index === 0 || sectionsOf(group, index).length > 0);
  const openGroup = shownGroups.find((group) => group.id === openGroups[kind]) ?? shownGroups[0];
  const reveal = useCallback((section: string) => {
    const owner = groups.find((group) => group.sections.includes(section)) ?? groups[0];
    if (owner) setOpenGroups((current) => ({ ...current, [kind]: owner.id }));
    setRevealed({ section });
  }, [groups, kind]);
  useEffect(() => {
    if (revealed) bodyRef.current?.querySelector(`[data-section="${revealed.section}"]`)?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  }, [revealed]);
  const trust = visibleSections.find((section) => section.id === "trust");

  const widthStorageKey = `workbench:detailDrawerWidth:${projectRoot ?? "default"}`;
  const [drawerWidth, setDrawerWidth] = useState(() => readDrawerWidth(widthStorageKey));
  const dragStart = useRef<{ x: number; width: number; pointerId: number } | null>(null);

  useEffect(() => {
    setDrawerWidth(readDrawerWidth(widthStorageKey));
  }, [widthStorageKey]);

  const commitDrawerWidth = useCallback((nextWidth: number) => {
    const clamped = clampDrawerWidth(nextWidth);
    setDrawerWidth(clamped);
    sessionStorage.setItem(widthStorageKey, String(clamped));
  }, [widthStorageKey]);

  const onDrawerResizeStart = useCallback((event: PointerEvent<HTMLDivElement>) => {
    dragStart.current = {
      x: event.clientX,
      width: drawerWidth,
      pointerId: event.pointerId,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }, [drawerWidth]);

  const onDrawerResizeMove = useCallback((event: PointerEvent<HTMLDivElement>) => {
    const start = dragStart.current;
    if (!start || start.pointerId !== event.pointerId) return;
    commitDrawerWidth(start.width + start.x - event.clientX);
  }, [commitDrawerWidth]);

  const onDrawerResizeEnd = useCallback((event: PointerEvent<HTMLDivElement>) => {
    const start = dragStart.current;
    if (!start || start.pointerId !== event.pointerId) return;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    dragStart.current = null;
  }, []);

  if (resolved === null) return null;

  const onGroupKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const at = shownGroups.indexOf(openGroup) + step + shownGroups.length;
    const next = shownGroups[at % shownGroups.length];
    setOpenGroups((current) => ({ ...current, [kind]: next.id }));
    event.currentTarget.querySelector<HTMLElement>(`#detail-group-tab-${next.id}`)?.focus();
  };

  return (
    <aside
      role="dialog"
      aria-labelledby={DETAIL_HEADER_TITLE_ID}
      data-testid="detail-drawer"
      className="detail-drawer"
      style={{
        width: embedded ? "100%" : drawerWidth,
        flex: embedded ? "1 1 auto" : `0 0 ${drawerWidth}px`,
        minWidth: 0,
        minHeight: 0,
        height: embedded ? "100%" : undefined,
        position: "relative",
        borderLeft: embedded ? 0 : "1px solid var(--separator)",
        overflowY: "auto",
        background: "var(--bg-canvas)",
      }}
    >
      {!embedded && <div
        role="separator"
        aria-label="Resize detail drawer"
        aria-orientation="vertical"
        aria-valuemin={MIN_DRAWER_WIDTH}
        aria-valuemax={MAX_DRAWER_WIDTH}
        aria-valuenow={drawerWidth}
        data-testid="detail-drawer-resizer"
        tabIndex={0}
        onPointerDown={onDrawerResizeStart}
        onPointerMove={onDrawerResizeMove}
        onPointerUp={onDrawerResizeEnd}
        onPointerCancel={onDrawerResizeEnd}
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft") {
            event.preventDefault();
            commitDrawerWidth(drawerWidth + 24);
          }
          if (event.key === "ArrowRight") {
            event.preventDefault();
            commitDrawerWidth(drawerWidth - 24);
          }
        }}
        className="detail-drawer__resizer"
      />}
      {showTabs && tabs.length > 0 && setActiveTab && closeTab && (
        <DetailDrawerTabs
          tabs={tabs}
          nodes={model.nodes}
          edges={model.edges}
          activeTabId={activeTabId}
          onActive={setActiveTab}
          onClose={closeTab}
          lastEvictedTabId={lastEvictedTabId}
        />
      )}
      <NodeOperationContextProvider node={resolved}>
        <DetailHeader
          node={resolved}
          onClose={onClose}
          onShowJson={onShowJson}
          projectRoot={projectRoot}
          windowControls={windowControls}
          windowDragHandle={windowDragHandle}
        />
        {!collapsed && !openGroup && slots.lead?.(resolved)}
        {!collapsed && !openGroup && visibleSections.map((s) => (
          <s.Component key={s.id} node={resolved} />
        ))}
        {!collapsed && openGroup && (
          <DetailNavigationContext.Provider value={reveal}>
            {trust && <trust.Component node={resolved} />}
            {shownGroups.length > 1 && (
              <Segmented variant="bar" className="detail-groups" role="tablist" aria-label="Details" onKeyDown={onGroupKeyDown}>
                {shownGroups.map((group) => (
                  <button
                    key={group.id}
                    type="button"
                    role="tab"
                    id={`detail-group-tab-${group.id}`}
                    aria-controls={`detail-group-${group.id}`}
                    aria-selected={group === openGroup}
                    tabIndex={group === openGroup ? 0 : -1}
                    onClick={() => setOpenGroups((current) => ({ ...current, [kind]: group.id }))}
                  >
                    {group.label}
                  </button>
                ))}
              </Segmented>
            )}
            <div ref={bodyRef} className="detail-body">
              {shownGroups.map((group) => {
                const index = groups.indexOf(group);
                return (
                  <div
                    key={group.id}
                    id={`detail-group-${group.id}`}
                    className="detail-group"
                    {...(shownGroups.length > 1 ? { role: "tabpanel", "aria-labelledby": `detail-group-tab-${group.id}` } : {})}
                    hidden={group !== openGroup}
                  >
                    {index === 0 && slots.lead?.(resolved)}
                    {sectionsOf(group, index).map((s) => (
                      <div key={s.id} className="detail-section" data-section={s.id}>
                        <s.Component node={resolved} />
                      </div>
                    ))}
                  </div>
                );
              })}
            </div>
          </DetailNavigationContext.Provider>
        )}
      </NodeOperationContextProvider>
    </aside>
  );
}
