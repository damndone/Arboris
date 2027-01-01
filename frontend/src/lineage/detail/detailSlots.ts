// v1.9.0 — what a host may add to or take out of node details. The workspace
// puts the result view under the header and leaves out sections whose job
// moved elsewhere (Ask AI is the Agent column now). The classic shell
// provides nothing, so its details are unchanged.

import { createContext, type ReactNode } from "react";
import type { GraphViewNode } from "../api/graphViewTypes";

/** One tab of node details: the registered sections it holds, by id. */
export interface DetailGroup {
  id: string;
  label: string;
  sections: readonly string[];
}

export interface DetailSlots {
  hiddenSections?: ReadonlySet<string>;
  lead?: (node: GraphViewNode) => ReactNode;
  /** Tabs for this node. The first also holds the lead and every section no tab names. */
  groups?: (node: GraphViewNode) => readonly DetailGroup[];
}

export const DetailSlotsContext = createContext<DetailSlots>({});

/** Opens the tab that holds a section and brings the section into view. */
export const DetailNavigationContext = createContext<(sectionId: string) => void>(() => undefined);
