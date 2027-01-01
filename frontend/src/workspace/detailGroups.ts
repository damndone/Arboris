import type { DetailGroup } from "../lineage/detail/detailSlots";
import type { GraphViewNode } from "../lineage/api/graphViewTypes";

const COMPARE: DetailGroup = { id: "compare", label: "Compare", sections: ["compareWithSource", "compareNodes"] };

const MODEL: readonly DetailGroup[] = [
  { id: "result", label: "Result", sections: ["armaGarchResult"] },
  { id: "specification", label: "Specification", sections: ["estimatedEquation", "roleGroups", "decision", "operation", "armaGarchOperation"] },
  COMPARE,
  { id: "reproduce", label: "Reproduce", sections: ["scriptExport", "code"] },
  { id: "history", label: "History", sections: ["lineage", "basic"] },
];

const DATASET: readonly DetailGroup[] = [
  { id: "overview", label: "Overview", sections: ["decision", "lineage", "basic"] },
  { id: "explore", label: "Explore", sections: ["statisticalExploration"] },
  { id: "transform", label: "Transform", sections: ["dataColumnCast", "operation"] },
  { id: "code", label: "Code", sections: ["codeExecute", "code"] },
  COMPARE,
];

const REPORT: readonly DetailGroup[] = [
  { id: "report", label: "Report", sections: [] },
  { id: "details", label: "Details", sections: ["basic", "lineage", "decision"] },
  COMPARE,
];

const STEP: readonly DetailGroup[] = [
  { id: "overview", label: "Overview", sections: ["compareNode", "nativeResearchResult", "decision", "lineage", "basic"] },
  COMPARE,
];

const DRAFT: readonly DetailGroup[] = [{ id: "overview", label: "Overview", sections: [] }];

/** What each kind of step is opened for, one tab per task. */
export function detailGroups(node: GraphViewNode): readonly DetailGroup[] {
  if (node.isDraft) return DRAFT;
  if (node.kind === "model") return MODEL;
  if (node.kind === "dataset_stage" || node.kind === "dataset") return DATASET;
  if (node.kind === "report") return REPORT;
  return STEP;
}
