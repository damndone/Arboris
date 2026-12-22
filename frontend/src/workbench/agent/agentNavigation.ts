import { createContext, useContext } from "react";
import {
  parseWorkbenchUrl,
  writeWorkbenchUrl,
  type WorkbenchUrlSlice,
} from "../state/urlSchema";
import type { AgentNavigationRef } from "./agentTypes";
import {parseTabsParams, reduceOpenTab, writeTabsParams} from "../state/tabsSchema";

let api: Promise<typeof import("./agentApi")> | undefined;
export function loadNavigationApi() {
  return api ??= import("./agentApi").catch(error => {
    api = undefined;
    throw error;
  });
}

export type AgentNavigationHandler = (ref: AgentNavigationRef) => boolean;

export const AgentNavigationContext = createContext<AgentNavigationHandler | null>(null);

export function useAgentNavigationOptional(): AgentNavigationHandler | null {
  return useContext(AgentNavigationContext);
}

/** Apply one verified navigation ref without constructing an arbitrary URL. */
export function applyAgentNavigationRef(
  params: URLSearchParams,
  ref: AgentNavigationRef,
): URLSearchParams {
  let out = new URLSearchParams(params);
  if (!ref.available) return out;

  const href = ref.href;
  if (href.run_id) out.set("run", href.run_id);
  if (href.forest_node_key) {
    const tabs = parseTabsParams(out);
    const clock = Math.max(0, ...tabs.tabs.map(tab => tab.openedAt));
    out = writeTabsParams(out, reduceOpenTab(tabs, clock, href.forest_node_key).next);
  }

  const current = parseWorkbenchUrl(out);
  if (href.view === "graph") {
    const focusKey = href.forest_node_key || href.node_ref || null;
    const next: WorkbenchUrlSlice = {
      ...current,
      view: "graph",
      focusKey,
      pinned: focusKey !== null,
      // A graph output can have one backend-verified child Agent session.
      // Carry only that explicit binding across the run switch; arbitrary
      // graph navigation retains the existing URL state as before.
      agentSessionId: href.session_id ?? current.agentSessionId,
      diffFocused: false,
    };
    return writeWorkbenchUrl(out, next);
  }

  const next: WorkbenchUrlSlice = {
    ...current,
    view: "graph",
    focusKey: href.forest_node_key ?? current.focusKey,
    bottomPanel: "agent",
    agentSessionId: href.session_id,
    agentEntryId: href.entry_id,
    operationRecordId: href.operation_record_id,
    diffFocused: href.diff === "1",
  };
  return writeWorkbenchUrl(out, next);
}
