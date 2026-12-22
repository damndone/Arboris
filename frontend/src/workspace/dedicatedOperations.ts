import type { Operation, Target } from "../manual/manualApi";
import type { ViewMode } from "../workbench/state/urlSchema";

export type Surface = NonNullable<Operation["execution"]["surface"]>;

export interface DedicatedContext {
  /** Make the target's run active and select its step on the map. */
  focus(target: Target): void;
  setView(view: ViewMode): void;
  openNewAnalysis?(): void;
  openAnalyze(target?: Target): void;
  closeAnalyze(): void;
  /** Create a branch proposal from a saved step and open it in the Agent. */
  proposeFork(target: Target & { run_id: string; node_id: string }): Promise<void>;
}

const VIEW: Partial<Record<Surface, ViewMode>> = { graph: "graph", data: "data", table: "table", notebook: "plans" };

/** Resolves to an error message for the person, or null when it went through. */
export async function openDedicated(op: Operation, target: Target | undefined, ctx: DedicatedContext): Promise<string | null> {
  const surface: Surface = op.execution.surface ?? "graph";
  try {
    if (surface === "agent") {
      if (!target || !("run_id" in target) || !("node_id" in target)) return "Select a saved step before creating a branch.";
      await ctx.proposeFork(target);
    } else if (surface === "analyze") {
      ctx.openAnalyze(target);
      return null;
    } else if (surface === "new_analysis") {
      if (!ctx.openNewAnalysis) return "New analysis is not available in this view.";
      ctx.openNewAnalysis();
    } else {
      if (target && "run_id" in target) ctx.focus(target);
      ctx.setView(VIEW[surface] ?? "graph");
    }
    ctx.closeAnalyze();
    return null;
  } catch (error) {
    return error instanceof Error ? error.message : String(error);
  }
}
