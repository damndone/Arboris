import { useCallback } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useForest } from "../workbench/ForestContext";
import { useWorkbenchOptional } from "../workbench/WorkbenchStateProvider";
import type { ViewMode } from "../workbench/state/urlSchema";
import type { RunOverview } from "./runOverview";

/** Shows one analysis in a view; on the map its model is selected. A run the map does not hold opens on its own page. */
export function useOpenRun(projectRoot: string): (run: RunOverview, view?: ViewMode) => void {
  const [searchParams] = useSearchParams();
  const forest = useForest();
  const dispatch = useWorkbenchOptional()?.dispatch;
  const navigate = useNavigate();
  return useCallback((run, requested) => {
    if (!forest || !dispatch || !forest.forest.heads.some((head) => head.runId === run.runId)) {
      const params = new URLSearchParams({ project_root: projectRoot, tab: "lineage" });
      const kept = requested ?? searchParams.get("view");
      if (kept && kept !== "graph" && kept !== "home") params.set("view", kept);
      navigate(`/runs/${encodeURIComponent(run.runId)}?${params}`);
      return;
    }
    const view = requested ?? "graph";
    if (view === "graph" && run.modelNodeKey) dispatch.selectByCanvasClick(run.modelNodeKey);
    dispatch.setView(view);
    forest.setActiveRunId(run.runId);
  }, [dispatch, forest, navigate, projectRoot, searchParams]);
}
