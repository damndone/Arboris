import { useEffect, useState } from "react";
import { fetchLlmConfig } from "../llm/llmApi";
import type { LlmConfigInfo } from "../llm/llmTypes";
import { useStartModel } from "../launcher/useStartModel";
import { useAgentSurfaceOptional } from "../workbench/agent/AgentSurfaceContext";
import type { AgentModelOption, AgentModelSettings } from "../workbench/agent/agentTypes";

export interface ReportModel {
  model: string;
  options: AgentModelOption[];
  windowTokens: number | null;
  switching: boolean;
  /** The saved choice could not be changed. */
  error: string | null;
  select: (requestModel: string) => void;
  changeSettings?: (requestModel: string, patch: AgentModelSettings) => void;
}

/**
 * The model that writes the report. It is the Agent's choice when the Agent is
 * loaded; otherwise the saved provider is read directly, so the picker works
 * without the Agent.
 */
export function useReportModel(): ReportModel {
  const agent = useAgentSurfaceOptional();
  const shared = agent && agent.modelOptions.length > 0 ? agent : null;
  const [config, setConfig] = useState<LlmConfigInfo | null>(null);
  const [unreachable, setUnreachable] = useState(false);
  const [switching, setSwitching] = useState(false);
  const direct = !shared;
  useEffect(() => {
    if (!direct) return undefined;
    let live = true;
    fetchLlmConfig().then(
      (loaded) => live && setConfig(loaded),
      () => live && setUnreachable(true),
    );
    return () => {
      live = false;
    };
  }, [direct]);
  const saved = useStartModel(direct ? config : null);

  if (!shared) {
    return {
      model: saved.model || (unreachable ? "Models unavailable" : "No model connected"),
      options: saved.options,
      windowTokens: saved.current?.context_window_tokens ?? config?.context_window_tokens ?? null,
      switching: false,
      error: saved.error,
      select: saved.select,
      changeSettings: saved.changeSettings,
    };
  }
  return {
    model: shared.model,
    options: shared.modelOptions,
    windowTokens: shared.modelOptions.find((option) => option.request_model === shared.model)?.context_window_tokens
      ?? shared.contextWindowTokens ?? null,
    switching,
    error: null,
    select: (requestModel) => {
      setSwitching(true);
      void shared.setModel(requestModel).finally(() => setSwitching(false));
    },
    changeSettings: shared.setModelSettings
      ? (requestModel, patch) => void shared.setModelSettings?.(requestModel, patch)
      : undefined,
  };
}
