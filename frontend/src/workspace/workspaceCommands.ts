import type { Operation, Target } from "../manual/manualApi";
import { createContext, useContext } from "react";
import type { AnalysisReplay, AnalysisTarget } from "../manual/OperationsPanel";

export interface WorkspaceCommands {
  analyze(search?: string, replay?: AnalysisReplay): void;
  fitModel?(target: Extract<AnalysisTarget, { kind: "dataset_node" }>): void;
  showAgent(): void;
  dedicated?(op: Operation, target?: Target): Promise<string | null>;
}

export const WorkspaceCommandsContext = createContext<WorkspaceCommands | null>(null);

export function useWorkspaceCommands(): WorkspaceCommands | null {
  return useContext(WorkspaceCommandsContext);
}
