import type { CSSProperties, KeyboardEvent } from "react";
import { primaryRole, rolesByVariable } from "../graph/variableRoles";
import { roleColorVar } from "../roles";
import { useForest } from "../../workbench/ForestContext";
import { stepRunLabel } from "../runRail/runFormat";
import type { GraphViewEdge, GraphViewNode } from "../api/graphViewTypes";
import type { TabState } from "../../workbench/state/tabsSchema";

export interface DetailDrawerTabsProps {
  tabs: TabState[];
  nodes: GraphViewNode[];
  edges?: GraphViewEdge[];
  activeTabId: string | null;
  onActive: (id: string) => void;
  onClose: (id: string) => void;
  lastEvictedTabId?: string | null;
}

export function DetailDrawerTabs({
  tabs,
  nodes,
  edges = [],
  activeTabId,
  onActive,
  onClose,
  lastEvictedTabId,
}: DetailDrawerTabsProps) {
  const forest = useForest();
  if (tabs.length === 0) return null;

  const roles = rolesByVariable(edges, nodes.find(node => node.kind === "model")?.id ?? "");
  const activeIndex = Math.max(
    0,
    tabs.findIndex((tab) => tab.id === activeTabId),
  );

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (tabs.length === 0) return;
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    event.preventDefault();
    const delta = event.key === "ArrowRight" ? 1 : -1;
    const nextIndex = (activeIndex + delta + tabs.length) % tabs.length;
    onActive(tabs[nextIndex].id);
  };

  return (
    <div className="detail-tabs detail-tabs--versions" data-testid="detail-drawer-tabs">
      <div
        className="detail-tabs__strip detail-tabs__strip--compact"
        role="tablist"
        aria-label="Open workspace panels"
        tabIndex={0}
        onKeyDown={onKeyDown}
      >
        {tabs.map((tab) => {
          const node = tab.kind === "node" ? nodes.find(item => item.id === tab.id || item.nodeKey === tab.nodeKey) : undefined;
          const run = node?.kind === "model" || node?.kind === "report"
            ? stepRunLabel(node, forest?.forest, forest?.activeRunId) : null;
          const name = tab.kind === "report-review" ? "Report review" : node?.title ?? tab.nodeKey;
          const label = run ? `${name} · ${run}` : name;
          const nodeRoles = node && roles.get(node.id);
          const roleStyle = nodeRoles?.length
            ? { "--role-color": roleColorVar(primaryRole(nodeRoles)) } as CSSProperties
            : undefined;
          const isActive = tab.id === activeTabId;
          return (
            <span
              className="detail-tabs__item"
              data-stage={tab.kind === "report-review" ? "report" : node?.stage ?? "unknown"}
              style={roleStyle}
              data-active={isActive ? "true" : undefined}
              key={tab.id}
            >
              <button
                type="button"
                className="detail-tabs__tab"
                role="tab"
                aria-current={isActive ? "true" : undefined}
                title={label}
                aria-label={label}
                onClick={() => onActive(tab.id)}
              >
                <span className="detail-tabs__name">{name}</span>
                {run && <span className="detail-tabs__run">{run}</span>}
              </button>
              <button
                type="button"
                className="detail-tabs__close"
                aria-label={`Close ${label} tab`}
                onClick={() => onClose(tab.id)}
              >
                ×
              </button>
            </span>
          );
        })}
      </div>
      {lastEvictedTabId && (
        <div className="detail-tabs__notice" role="status">
          Oldest tab closed to keep 8 tabs.
        </div>
      )}
    </div>
  );
}
