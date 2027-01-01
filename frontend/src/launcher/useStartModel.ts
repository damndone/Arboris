import { useCallback, useEffect, useRef, useState } from "react";
import { fetchLlmProviders, updateLlmProvider } from "../llm/llmApi";
import type { LlmConfigInfo, LlmModel, LlmProvider, ProviderUpsertInput } from "../llm/llmTypes";
import type { AgentModelSettings } from "../workbench/agent/agentTypes";
import { errorText } from "./startScreen";

export interface StartModel {
  model: string;
  options: LlmModel[];
  current: LlmModel | undefined;
  error: string | null;
  select: (requestModel: string) => void;
  changeSettings: (requestModel: string, patch: AgentModelSettings) => void;
}

function configuredModel(config: LlmConfigInfo): LlmModel[] {
  if (!config.model) return [];
  return [{
    display_name: config.model,
    request_model: config.model,
    context_window_tokens: config.context_window_tokens,
    supports_1m: config.supports_1m,
    supports_vision: config.supports_vision,
    reasoning_efforts: [],
    reasoning_effort: null,
    context_limit_tokens: null,
  }];
}

/** The connected provider's models, and the same saved choice the project composer reads. */
export function useStartModel(config: LlmConfigInfo | null): StartModel {
  const [provider, setProvider] = useState<LlmProvider | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef<LlmProvider | null>(null);
  const writes = useRef<Promise<void>>(Promise.resolve());
  const providerId = config?.configured ? config.provider_id : null;

  useEffect(() => {
    if (!providerId) return;
    let live = true;
    fetchLlmProviders()
      .then(({ providers }) => {
        if (!live) return;
        latest.current = providers.find((candidate) => candidate.id === providerId) ?? null;
        setProvider(latest.current);
      })
      .catch((problem: unknown) => live && setError(errorText(problem)));
    return () => {
      live = false;
    };
  }, [providerId]);

  const save = useCallback((change: (from: LlmProvider) => ProviderUpsertInput) => {
    writes.current = writes.current.then(async () => {
      if (!latest.current) return;
      setError(null);
      try {
        latest.current = await updateLlmProvider(latest.current.id, change(latest.current));
        setProvider(latest.current);
      } catch (problem) {
        setError(errorText(problem));
      }
    });
  }, []);

  const model = provider?.model ?? config?.model ?? "";
  const options = provider?.models.length ? provider.models : config ? configuredModel(config) : [];
  return {
    model,
    options,
    current: options.find((option) => option.request_model === model),
    error,
    select: (requestModel) => {
      if (requestModel !== latest.current?.model) save(() => ({ model: requestModel }));
    },
    changeSettings: (requestModel, patch) => save((from) => ({
      models: from.models.map((item) => (item.request_model === requestModel ? { ...item, ...patch } : item)),
    })),
  };
}
