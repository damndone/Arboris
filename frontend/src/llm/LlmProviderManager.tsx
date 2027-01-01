import { useAgentEnabled } from "../workbench/featureFlags";
import { useEffect, useState } from "react";
import { AppearanceSettings } from "../workspace/AppearanceSettings";
import { LlmProviderEditor } from "./LlmProviderEditor";
import { AgentExtensionsPanel } from "../workbench/AgentExtensionsPanel";
import { MemorySettingsPanel } from "../workbench/MemorySettingsPanel";
import { AgentInstructionsPanel } from "../workbench/AgentInstructionsPanel";
import { AgentPermissionsPanel } from "../workbench/AgentPermissionsPanel";
import {
  activateLlmProvider,
  deleteLlmProvider,
  detectLlmProviderModels,
  fetchLlmProviders,
  probeLlmProvider,
  refreshLlmProviderModels,
  updateLlmProvider,
} from "./llmApi";
import type { LlmProvider } from "./llmTypes";
import { SettingsIndex } from "../settings/SettingsIndex";
import { SETTINGS_TITLES, settingsGroups } from "../settings/settingsSection";
import type { SettingsSection } from "../settings/settingsSection";
import { SettingsPage } from "../settings/SettingsPage";
import { MoreMenu } from "../workspace/MoreMenu";
import { PlusIcon, ReloadIcon } from "../workspace/icons";
import { firstFree } from "./modelDraft";
import "./llmProviders.css";

export interface LlmProviderManagerProps {
  onBack: () => void;
  projectRoot?: string;
  /** Opens this section directly; Back then leaves Settings instead of showing its list. */
  openAt?: SettingsSection;
}

type ProbeState = "idle" | "loading" | "success" | "error";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Request failed";
}

export function LlmProviderManager({ onBack, projectRoot, openAt }: LlmProviderManagerProps) {
  const enabled = useAgentEnabled();
  const [providers, setProviders] = useState<LlmProvider[]>([]);
  const [activeProviderId, setActiveProviderId] = useState<string | null>(null);
  const [editingProvider, setEditingProvider] = useState<LlmProvider | null | undefined>(undefined);
  const [isCopy, setIsCopy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [probeStates, setProbeStates] = useState<Record<string, ProbeState>>({});
  const groups = settingsGroups(enabled, Boolean(projectRoot));
  const usable = (section: SettingsSection | undefined) => (
    section && groups.some((group) => group.sections.includes(section)) ? section : null
  );
  const direct = usable(openAt);
  const [opened, setOpened] = useState<SettingsSection | null>(direct);
  const section = usable(opened ?? undefined);
  const fromIndex = section !== null && section !== direct;

  async function refreshProviders() {
    setLoading(true);
    setError(null);
    try {
      const result = await fetchLlmProviders();
      setProviders(result.providers);
      setActiveProviderId(result.active_provider_id);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (enabled) void refreshProviders();
  }, [enabled]);

  async function activate(providerId: string) {
    setBusyId(providerId);
    setError(null);
    setStatus(null);
    try {
      await activateLlmProvider(providerId);
      await refreshProviders();
      setStatus("Provider activated");
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusyId(null);
    }
  }

  async function remove(provider: LlmProvider) {
    if (!window.confirm(`Delete provider ${provider.name}?`)) return;
    setBusyId(provider.id);
    setError(null);
    setStatus(null);
    try {
      await deleteLlmProvider(provider.id);
      await refreshProviders();
      setStatus("Provider deleted");
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusyId(null);
    }
  }

  async function probe(providerId: string) {
    setProbeStates((current) => ({ ...current, [providerId]: "loading" }));
    setError(null);
    try {
      await probeLlmProvider(providerId);
      setProbeStates((current) => ({ ...current, [providerId]: "success" }));
    } catch (requestError) {
      setProbeStates((current) => ({ ...current, [providerId]: "error" }));
      setError(errorMessage(requestError));
    }
  }

  async function refreshModels(providerId: string, capabilitiesOnly = false) {
    setBusyId(providerId);
    setError(null);
    setStatus(null);
    try {
      const updated = await (capabilitiesOnly ? detectLlmProviderModels : refreshLlmProviderModels)(providerId);
      setProviders((current) => current.map((provider) => (
        provider.id === updated.id ? updated : provider
      )));
      setStatus(capabilitiesOnly ? `${updated.name} model capabilities checked` : `${updated.name} models refreshed`);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusyId(null);
    }
  }

  async function changeModel(providerId: string, model: string) {
    setBusyId(providerId);
    setError(null);
    setStatus(null);
    try {
      const updated = await updateLlmProvider(providerId, { model });
      setProviders((current) => current.map((provider) => (
        provider.id === updated.id ? updated : provider
      )));
      setStatus(`Model switched to ${updated.model}`);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusyId(null);
    }
  }

  const takenIds = providers.map((candidate) => candidate.id);

  function copy(provider: LlmProvider) {
    const copyId = firstFree(`${provider.id}-copy`, takenIds);
    setIsCopy(true);
    setEditingProvider({
      ...provider,
      id: copyId,
      name: `${provider.name} Copy`,
      key_present: false,
      models: provider.models.map((model) => ({ ...model })),
    });
  }

  if (enabled && editingProvider !== undefined) {
    return (
      <LlmProviderEditor
        provider={editingProvider}
        isCopy={isCopy}
        takenIds={takenIds}
        onBack={() => { setEditingProvider(undefined); setIsCopy(false); }}
        onSaved={() => {
          setEditingProvider(undefined);
          setIsCopy(false);
          void refreshProviders();
        }}
      />
    );
  }

  return (
    <SettingsPage
      testId="llm-provider-manager"
      titleId="llm-provider-manager-title"
      title={section ? SETTINGS_TITLES[section] : "Settings"}
      back={fromIndex
        ? { label: "Settings", name: "Back to Settings", onClick: () => setOpened(null) }
        : { label: "Back", name: "Back", onClick: onBack }}
      actions={section === "providers" ? (
        <button
          type="button"
          className={!loading && providers.length === 0 ? "ws-button ws-button--primary" : "ws-button"}
          onClick={() => { setIsCopy(false); setEditingProvider(null); }}
        >
          <PlusIcon />
          Add provider
        </button>
      ) : null}
      notice={section !== "providers" ? null : error ? (
        <div role="alert" data-testid="llm-provider-manager-error" data-tone="bad">{error}</div>
      ) : status ? <div aria-live="polite" data-testid="llm-provider-manager-status" data-tone="good">{status}</div> : null}
    >
      {section === null ? (
        <SettingsIndex
          groups={groups}
          provider={loading || error ? "" : providers.find((item) => item.id === activeProviderId)?.name ?? "Not connected"}
          onOpen={setOpened}
        />
      ) : section === "appearance" ? <AppearanceSettings />
        : section !== "providers" && projectRoot ? (
          section === "permissions" ? <AgentPermissionsPanel key={projectRoot} projectRoot={projectRoot} />
          : section === "extensions" ? <AgentExtensionsPanel projectRoot={projectRoot} />
          : section === "instructions" ? <AgentInstructionsPanel projectRoot={projectRoot} />
          : <MemorySettingsPanel projectRoot={projectRoot} />
        ) : <>

      {providers.length === 0 ? (
        <div className="llm-provider-empty" aria-live="polite">
          {loading ? "Loading providers…" : error
            ? <button type="button" className="ws-button" onClick={() => void refreshProviders()}>Try again</button>
            : "No providers configured."}
        </div>
      ) : null}

      <div data-testid="llm-provider-list" className="llm-provider-list">
        {providers.map((provider) => {
          const isActive = provider.id === activeProviderId;
          const probeState = probeStates[provider.id] ?? "idle";
          const modelOptions = provider.models.some((model) => model.request_model === provider.model)
            ? provider.models
            : [
                ...(provider.model ? [{ display_name: provider.model, request_model: provider.model, context_window_tokens: null }] : []),
                ...provider.models,
              ];
          const busy = busyId === provider.id;
          return (
            <article key={provider.id} aria-label={`${provider.name} provider`} className="llm-provider-card" data-active={isActive}>
              <header className="llm-provider-card__head">
                <strong>{provider.name}</strong>
                {isActive ? <span className="llm-provider-status" data-testid={`llm-provider-active-${provider.id}`}>Active</span> : null}
                <div className="llm-provider-card__actions">
                  {isActive ? null : <button type="button" className="ws-button" data-testid={`llm-provider-activate-${provider.id}`} disabled={busy} onClick={() => void activate(provider.id)}>Use</button>}
                  <button type="button" className="ws-button" onClick={() => void probe(provider.id)} disabled={probeState === "loading"}>{probeState === "loading" ? "Testing…" : "Test connection"}</button>
                  <button type="button" className="ws-button" data-testid={`llm-provider-edit-${provider.id}`} onClick={() => setEditingProvider(provider)}>Edit</button>
                  <button
                    type="button"
                    className="ws-icon-button llm-provider-reload"
                    aria-label={`Reload ${provider.name}`}
                    title="Reload saved settings"
                    data-busy={loading}
                    disabled={loading || busyId !== null}
                    onClick={() => void refreshProviders()}
                  >
                    <ReloadIcon />
                  </button>
                  <MoreMenu
                    label={`More actions for ${provider.name}`}
                    actions={[
                      { label: "Refresh models", testId: `llm-provider-refresh-models-${provider.id}`, disabled: busy, onSelect: () => void refreshModels(provider.id) },
                      {
                        label: "Detect capabilities",
                        title: "Check provider-reported context limits, reasoning options, and vision for the mapped models",
                        testId: `llm-provider-detect-models-${provider.id}`,
                        disabled: busy,
                        onSelect: () => void refreshModels(provider.id, true),
                      },
                      { label: "Copy", testId: `llm-provider-copy-${provider.id}`, onSelect: () => copy(provider) },
                      { label: "Delete", testId: `llm-provider-delete-${provider.id}`, danger: true, disabled: busy, onSelect: () => void remove(provider) },
                    ]}
                  />
                </div>
              </header>
              <p className="llm-provider-card__facts">
                <span>{provider.base_url || "No base URL"}</span>
                {provider.key_present ? null : <span data-tone="bad">API key missing</span>}
                <span role="status" data-tone={probeState === "success" ? "good" : "bad"}>
                  {probeState === "success" ? "Reachable" : probeState === "error" ? "Connection failed" : ""}
                </span>
              </p>
              <div
                data-testid={`llm-provider-models-${provider.id}`}
                className="llm-provider-models"
                role="group"
                aria-label={`Models of ${provider.name}`}
              >
                {modelOptions.length > 0
                  ? modelOptions.map((model) => (
                    <button key={model.request_model} type="button" className="llm-model-card"
                      aria-label={`Use model ${model.display_name}`}
                      aria-pressed={model.request_model === provider.model}
                      title={`${model.display_name}\n${model.request_model}${model.context_window_tokens !== null ? `\nContext: ${model.context_window_tokens.toLocaleString("en-US")} tokens` : ""}`}
                      disabled={busy}
                      onClick={() => { if (model.request_model !== provider.model) void changeModel(provider.id, model.request_model); }}>
                      {model.request_model === provider.model && <span aria-hidden="true">✓</span>}
                      <span className="llm-model-card-name">{model.display_name}</span>
                    </button>
                  ))
                  : <span>No models</span>}
              </div>
            </article>
          );
        })}
      </div>
      </>}
    </SettingsPage>
  );
}
