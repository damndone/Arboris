import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode, SelectHTMLAttributes } from "react";
import {
  createLlmProvider,
  discoverLlmProviderModels,
  probeLlmProvider,
  refreshLlmProviderModels,
  updateLlmProvider,
} from "./llmApi";
import { firstFree, fromDraft, modelsProblem, providerIdFor, toDraft } from "./modelDraft";
import type { ModelDraft } from "./modelDraft";
import { API_FORMATS, readProviderConfig } from "./providerConfig";
import type { ProviderConfig } from "./providerConfig";
import { presetForUrl, providerPresets } from "./providerPresets";
import type { LlmProvider, ProviderUpsertInput } from "./llmTypes";
import { ChoiceInput } from "../settings/ChoiceInput";
import type { Choice } from "../settings/ChoiceInput";
import { SettingsPage } from "../settings/SettingsPage";
import { useUnsavedChanges } from "../settings/unsavedChanges";
import { InfoHint } from "../theme/InfoHint";
import { ChevronIcon, CloseIcon, EyeIcon, PlusIcon, ReloadIcon } from "../workspace/icons";
import "./llmProviders.css";

export interface LlmProviderEditorProps {
  provider?: LlmProvider | null;
  isCopy?: boolean;
  /** IDs already in use; a new provider gets a different one. */
  takenIds?: readonly string[];
  onSaved: (provider: LlmProvider) => void;
  onBack: () => void;
}

type FieldErrors = Partial<Record<"id" | "name" | "baseUrl" | "model" | "models" | "timeout" | "config", string>>;
type Note = { text: string; tone: "good" | "bad" | "plain" };

const providerIdPattern = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const CUSTOM = "Custom";
const DEFAULT_TIMEOUT = "60";

const TIMEOUTS: Choice[] = [
  { value: "30", label: "30 seconds", detail: "" },
  { value: DEFAULT_TIMEOUT, label: "1 minute", detail: "" },
  { value: "120", label: "2 minutes", detail: "" },
  { value: "300", label: "5 minutes", detail: "" },
];

const WINDOWS: Choice[] = ["32K", "64K", "128K", "200K", "256K", "400K", "1M", "2M"].map((value) => ({ value }));

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Request failed";
}

function webUrl(value: string): URL | null {
  try {
    const url = new URL(value.trim());
    return url.protocol === "http:" || url.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

function Select({ children, ...select }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <div className="choice-input">
      <select {...select}>{children}</select>
      <span className="choice-input__toggle" data-passive="true" aria-hidden="true"><ChevronIcon direction="down" /></span>
    </div>
  );
}

function Row({ label, hint, error, children }: { label: string; hint?: ReactNode; error?: string; children: ReactNode }) {
  return (
    <div className="provider-form__row">
      <span className="provider-form__label">{label}{hint}</span>
      <div className="provider-form__control">
        {children}
        {error ? <p className="provider-form__note" data-tone="bad">{error}</p> : null}
      </div>
    </div>
  );
}

export function LlmProviderEditor({ provider, isCopy = false, takenIds = [], onSaved, onBack }: LlmProviderEditorProps) {
  const isEditing = Boolean(provider && !isCopy);
  const [presetName, setPresetName] = useState(provider ? presetForUrl(provider.base_url ?? "")?.name ?? CUSTOM : "");
  const [writtenId, setWrittenId] = useState<string | null>(provider?.id ?? null);
  const [name, setName] = useState(provider?.name ?? "");
  const [icon, setIcon] = useState(provider?.icon ?? "");
  const [notes, setNotes] = useState(provider?.notes ?? "");
  const [websiteUrl, setWebsiteUrl] = useState(provider?.website_url ?? "");
  const [baseUrl, setBaseUrl] = useState(provider?.base_url ?? "");
  const savedFormat = provider?.api_format ?? "openai-chat-completions";
  const [apiFormat, setApiFormat] = useState<ProviderConfig["api_format"]>(savedFormat);
  const unsavedFormat = isEditing && apiFormat !== savedFormat;
  const [dataLocation, setDataLocation] = useState<"local" | "remote">(provider?.data_location ?? "remote");
  const [apiKey, setApiKey] = useState("");
  const [showApiKey, setShowApiKey] = useState(false);
  const [clearApiKey, setClearApiKey] = useState(false);
  const [model, setModel] = useState(provider?.model ?? "");
  const [timeout, setTimeoutValue] = useState(String(provider?.timeout_s ?? DEFAULT_TIMEOUT));
  const [models, setModels] = useState<ModelDraft[]>(() => provider?.models.map(toDraft) ?? []);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  /** Counts the saves the form refused, so that each one moves the focus to what stopped it. */
  const [refusedSaves, setRefusedSaves] = useState(0);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [probeLoading, setProbeLoading] = useState(false);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [probeNote, setProbeNote] = useState<Note | null>(null);
  const [modelsNote, setModelsNote] = useState<Note | null>(null);
  const [advanced, setAdvanced] = useState(false);
  const [configOpen, setConfigOpen] = useState(false);
  /** The config as typed, until it can be read; otherwise the form writes it. */
  const [configText, setConfigText] = useState<string | null>(null);
  const discoveryGeneration = useRef(0);
  const listedByProvider = useRef(isEditing && models.length > 0);
  const formRef = useRef<HTMLDivElement>(null);
  const [addedRow, setAddedRow] = useState(-1);

  const id = writtenId ?? providerIdFor(name, takenIds);
  const preset = providerPresets.find((candidate) => candidate.name === presetName);
  const seconds = Number(timeout);

  useEffect(() => {
    if (refusedSaves) formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [refusedSaves]);

  useEffect(() => {
    if (addedRow >= 0) formRef.current?.querySelector<HTMLElement>(`[data-model-row="${addedRow}"] input`)?.focus();
  }, [addedRow]);

  function invalidateDiscovery() {
    discoveryGeneration.current += 1;
    setModelsLoading(false);
    setModelsNote(listedByProvider.current
      ? { text: "Provider settings changed; refresh models or enter a model manually.", tone: "plain" }
      : null);
  }

  const payload = useMemo<ProviderConfig>(() => ({
    id: id.trim(),
    name: name.trim(),
    icon: icon.trim(),
    notes: notes.trim(),
    website_url: websiteUrl.trim(),
    base_url: baseUrl.trim(),
    api_format: apiFormat,
    data_location: dataLocation,
    model: model.trim(),
    timeout_s: seconds,
    models: models.map(fromDraft),
  }), [apiFormat, baseUrl, dataLocation, icon, id, model, models, name, notes, seconds, websiteUrl]);

  const [saved, setSaved] = useState(payload);
  useUnsavedChanges(Boolean(apiKey) || clearApiKey || configText !== null || JSON.stringify(payload) !== JSON.stringify(saved));

  function validate(): FieldErrors {
    const errors: FieldErrors = {};
    if (!isEditing) {
      if (!id.trim()) errors.id = "Provider ID is required";
      else if (!providerIdPattern.test(id.trim())) errors.id = "Provider ID must be a route-safe slug";
      else if (takenIds.includes(id.trim())) errors.id = "Another provider already uses this ID";
    }
    if (!name.trim()) errors.name = "Provider name is required";
    if (!baseUrl.trim()) errors.baseUrl = "Base URL is required";
    else if (!webUrl(baseUrl)) errors.baseUrl = "Base URL must be an absolute http(s) URL";
    if (!model.trim()) errors.model = "Default model is required";
    if (!(seconds > 0)) errors.timeout = "Timeout must be a number of seconds";
    const problem = modelsProblem(models);
    if (problem) errors.models = problem;
    if (configText !== null) errors.config = applyConfig(configText) ?? "Check the form, then save again";
    return errors;
  }

  function showConfigProblem(problem: string | null) {
    setFieldErrors((current) => ({ ...current, config: problem ?? undefined }));
  }

  /** Puts a hand-written config into the form; returns what stops it. */
  function applyConfig(source: string): string | null {
    const read = readProviderConfig(source);
    if ("problem" in read) return read.problem;
    const next = { ...payload, ...read.config };
    if (isEditing && next.id !== payload.id) return "The ID of a saved provider cannot change";
    if (next.api_format !== payload.api_format || next.base_url !== payload.base_url || next.timeout_s !== payload.timeout_s) invalidateDiscovery();
    if (read.config.id !== undefined) setWrittenId(next.id);
    if (next.base_url !== payload.base_url) setPresetName(presetForUrl(next.base_url)?.name ?? CUSTOM);
    setName(next.name);
    setIcon(next.icon);
    setNotes(next.notes);
    setWebsiteUrl(next.website_url);
    setApiFormat(next.api_format);
    setBaseUrl(next.base_url);
    setDataLocation(next.data_location);
    setModel(next.model);
    setTimeoutValue(String(next.timeout_s));
    if (read.config.models) setModels(read.config.models.map(toDraft));
    setConfigText(null);
    return null;
  }

  function choosePreset(next: string) {
    const chosen = providerPresets.find((candidate) => candidate.name === next);
    invalidateDiscovery();
    if (!isEditing && presetName) setApiKey("");
    setPresetName(next);
    if (!isEditing) setApiFormat(savedFormat);
    setDataLocation("remote");
    showConfigProblem(null);
    setConfigText(null);
    if (isEditing && !chosen) return;
    setName(chosen?.name ?? "");
    setBaseUrl(chosen?.endpoints[0].value ?? "");
    setWebsiteUrl(chosen?.website ?? "");
    if (isEditing) return;
    listedByProvider.current = false;
    setModelsNote(null);
    setWrittenId(null);
    setModels(chosen?.models.map(toDraft) ?? []);
    setModel(chosen?.models[0].request_model ?? "");
    setFieldErrors({});
  }

  function updateModel(index: number, patch: Partial<ModelDraft>) {
    setModels((current) => current.map((entry, entryIndex) => entryIndex === index ? { ...entry, ...patch } : entry));
  }

  function addModel() {
    setModels((current) => [...current, { display_name: "", request_model: "", window: "" }]);
    setAddedRow(models.length);
  }

  function removeModel(index: number) {
    const next = models.filter((_, entryIndex) => entryIndex !== index);
    if (models[index]?.request_model === model) setModel(next[0]?.request_model ?? "");
    setModels(next);
    setAddedRow(-1);
  }

  /**
   * A provider's list carries only IDs; what is already known about those models is kept.
   * A list that names none of the preset's models spells its IDs differently, so the preset's stay.
   */
  function adoptDiscovered(found: readonly ModelDraft[]) {
    const listed = new Set(found.map((entry) => entry.request_model));
    const fromPreset = (entry: ModelDraft) => preset?.models.some((known) => known.request_model === entry.request_model);
    const matched = models.filter((entry) => listed.has(entry.request_model));
    const kept = matched.length ? matched : models.filter(fromPreset);
    const known = new Set(kept.map((entry) => entry.request_model));
    setModels([...kept, ...found.filter((entry) => !known.has(entry.request_model))]);
    if (matched.length && !listed.has(model) && preset?.models.some((entry) => entry.request_model === model)) {
      setModel(preset.models.find((entry) => listed.has(entry.request_model))?.request_model ?? "");
    }
  }

  async function handleProbe() {
    if (!provider || unsavedFormat) return;
    setProbeLoading(true);
    setProbeNote(null);
    setRequestError(null);
    try {
      await probeLlmProvider(provider.id);
      setProbeNote({ text: "Connection successful", tone: "good" });
    } catch (error) {
      setProbeNote({ text: errorMessage(error), tone: "bad" });
    } finally {
      setProbeLoading(false);
    }
  }

  async function handleRefreshModels(automatic = false) {
    if (!isEditing) {
      if (!webUrl(baseUrl) || !apiKey.trim()) {
        if (!automatic) setModelsNote({ text: "Enter a valid Base URL and API key to fetch models, or enter a model manually.", tone: "bad" });
        return;
      }
    } else if (automatic) return;
    if (unsavedFormat) {
      setModelsNote({ text: "Save the API format before refreshing models.", tone: "plain" });
      return;
    }
    const generation = ++discoveryGeneration.current;
    setModelsLoading(true);
    setModelsNote(null);
    setRequestError(null);
    try {
      const result = isEditing && provider?.id
        ? await refreshLlmProviderModels(provider.id)
        : await discoverLlmProviderModels({ ...(apiFormat !== savedFormat ? { api_format: apiFormat } : {}), base_url: baseUrl.trim(), api_key: apiKey.trim(), timeout_s: seconds || Number(DEFAULT_TIMEOUT) });
      if (generation !== discoveryGeneration.current) return;
      if ("model" in result) {
        setModels(result.models.map(toDraft));
        setModel(result.model);
        setSaved((current) => ({ ...current, model: result.model, models: result.models.map(toDraft).map(fromDraft) }));
      } else if (result.models.length) adoptDiscovered(result.models.map(toDraft));
      listedByProvider.current = result.models.length > 0;
      setAddedRow(-1);
      setModelsNote(result.models.length
        ? { text: isEditing ? "Models refreshed" : "Models discovered", tone: "good" }
        : { text: "No models returned; enter a model manually.", tone: "bad" });
    } catch (error) {
      if (generation === discoveryGeneration.current) {
        setModelsNote({ text: `Unable to fetch models; enter a model manually. ${errorMessage(error)}`, tone: "bad" });
      }
    } finally {
      if (generation === discoveryGeneration.current) setModelsLoading(false);
    }
  }

  async function handleSave() {
    const errors = validate();
    setFieldErrors(errors);
    setRequestError(null);
    setSuccess(null);
    if (errors.id || errors.timeout || errors.config) setAdvanced(true);
    if (errors.config) setConfigOpen(true);
    if (Object.keys(errors).length > 0) {
      setRefusedSaves((count) => count + 1);
      return;
    }

    const { id: newId, ...rest } = payload;
    const input: ProviderUpsertInput = {
      ...(isEditing ? {} : { id: newId }),
      ...rest,
      website_url: rest.website_url || null,
      ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      ...(clearApiKey ? { clear_api_key: true } : {}),
    };

    setSaving(true);
    try {
      const saved = isEditing && provider?.id
        ? await updateLlmProvider(provider.id, input)
        : await createLlmProvider(input);
      setSuccess("Provider saved");
      onSaved(saved);
    } catch (error) {
      setRequestError(errorMessage(error));
    } finally {
      setSaving(false);
    }
  }

  const presetModels = preset?.models ?? [];
  const defaultChoices: Choice[] = (models.some((entry) => entry.request_model) ? models : presetModels)
    .filter((entry, index, all) => entry.request_model && all.findIndex((other) => other.request_model === entry.request_model) === index)
    .map((entry) => ({ value: entry.request_model, label: entry.display_name || entry.request_model }));
  const rowChoices = (own: string): Choice[] => presetModels
    .filter((entry) => entry.request_model === own || !models.some((used) => used.request_model === entry.request_model))
    .map((entry) => ({ value: entry.request_model, label: entry.display_name }));
  const keyPage = webUrl(websiteUrl);

  return (
    <SettingsPage
      testId="llm-provider-editor"
      titleId="llm-provider-editor-title"
      title={isEditing ? "Edit provider" : "Add provider"}
      back={{ label: "LLM providers", name: "Back to LLM providers", onClick: onBack }}
      actions={<>
        <button type="button" className="ws-button" onClick={onBack} disabled={saving}>Cancel</button>
        <button type="button" className="ws-button ws-button--primary" onClick={() => void handleSave()} disabled={saving}>{saving ? "Saving…" : "Save"}</button>
      </>}
      notice={requestError
        ? <div role="alert" data-testid="llm-provider-editor-error" data-tone="bad">{requestError}</div>
        : success ? <div aria-live="polite" data-testid="llm-provider-editor-success" data-tone="good">{success}</div> : null}
    >
      <div ref={formRef} className="provider-form">
        <section className="provider-form__card">
          <Row label="Provider">
            <Select aria-label="provider preset" value={presetName} onChange={(event) => choosePreset(event.target.value)}>
              {presetName ? null : <option value="">Choose a provider</option>}
              {providerPresets.map((entry) => <option key={entry.name} value={entry.name}>{entry.name}</option>)}
              <option value={CUSTOM}>{CUSTOM}</option>
            </Select>
          </Row>
          <Row label="Name" error={fieldErrors.name}>
            <input aria-label="provider name" aria-invalid={Boolean(fieldErrors.name)} value={name} onChange={(event) => setName(event.target.value)} />
          </Row>
          <Row label="Base URL" error={fieldErrors.baseUrl}>
            <div className="provider-form__line">
              <ChoiceInput
                aria-label="base url"
                aria-invalid={Boolean(fieldErrors.baseUrl)}
                inputMode="url"
                placeholder="https://"
                value={baseUrl}
                choices={preset?.endpoints ?? providerPresets.map((entry) => ({ value: entry.endpoints[0].value, label: entry.name }))}
                onChange={(value) => { invalidateDiscovery(); setBaseUrl(value); }}
                onBlur={() => void handleRefreshModels(true)}
              />
              {isEditing ? <button type="button" className="ws-button" onClick={() => void handleProbe()} disabled={probeLoading || unsavedFormat}>{probeLoading ? "Testing…" : "Test connection"}</button> : null}
            </div>
            {probeNote ? <p aria-live="polite" className="provider-form__note" data-tone={probeNote.tone}>{probeNote.text}</p> : null}
          </Row>
          <Row label="API format">
            <Select aria-label="API format" value={apiFormat} onChange={(event) => {
              invalidateDiscovery();
              setProbeNote(null);
              setApiFormat(event.target.value as ProviderConfig["api_format"]);
            }}>
              {Object.entries(API_FORMATS).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
            </Select>
            {unsavedFormat && <span className="provider-form__note">Save the API format before testing the connection.</span>}
          </Row>
          <Row label="API key">
            <div className="provider-form__line">
              <div className="provider-form__secret">
                <input
                  aria-label="api key"
                  autoComplete="off"
                  spellCheck={false}
                  type={showApiKey ? "text" : "password"}
                  value={apiKey}
                  placeholder={provider?.key_present && !clearApiKey ? "Leave blank to keep the current key" : "Paste an API key"}
                  onChange={(event) => { invalidateDiscovery(); setApiKey(event.target.value); if (event.target.value) setClearApiKey(false); }}
                  onBlur={() => void handleRefreshModels(true)}
                />
                <button type="button" className="ws-icon-button" aria-label={showApiKey ? "Hide API key" : "Show API key"} title={showApiKey ? "Hide" : "Show"} onClick={() => setShowApiKey((visible) => !visible)}>
                  <EyeIcon crossed={showApiKey} />
                </button>
              </div>
              {provider?.key_present
                ? <button type="button" className="ws-button" aria-label="Clear API key" onClick={() => { invalidateDiscovery(); setApiKey(""); setClearApiKey(true); }}>Clear</button>
                : keyPage ? <a className="ws-button" href={keyPage.href} target="_blank" rel="noreferrer">Get a key</a> : null}
            </div>
            {clearApiKey ? <p data-testid="llm-provider-key-cleared" className="provider-form__note" data-tone="bad">The current key will be cleared.</p> : null}
          </Row>
          <Row
            label="Data processing"
            hint={<InfoHint label="About data processing">Choose this computer only when the model itself runs here. A gateway on localhost, such as Magpie, can still forward requests to the cloud.</InfoHint>}
          >
            <Select aria-label="Data processing location" value={dataLocation} onChange={(event) => setDataLocation(event.target.value as "local" | "remote")}>
              <option value="remote">Cloud or remote service</option>
              <option value="local">This computer</option>
            </Select>
          </Row>
        </section>

        <section className="provider-form__card" aria-labelledby="provider-form-models">
          <header className="provider-form__head">
            <h2 id="provider-form-models">Models</h2>
            <button type="button" className="ws-button" onClick={() => void handleRefreshModels()} disabled={modelsLoading}><ReloadIcon />{modelsLoading ? "Refreshing…" : "Refresh models"}</button>
            <button type="button" className="ws-button" onClick={addModel}><PlusIcon />Add model</button>
          </header>
          {modelsNote ? <p aria-live="polite" className="provider-form__note" data-tone={modelsNote.tone}>{modelsNote.text}</p> : null}
          <Row label="Default model" error={fieldErrors.model}>
            <ChoiceInput aria-label="default model" aria-invalid={Boolean(fieldErrors.model)} spellCheck={false} value={model} choices={defaultChoices} onChange={setModel} />
          </Row>
          {models.length ? (
            <div className="provider-models" role="group" aria-label="Model mappings">
              <div className="provider-models__row" aria-hidden="true"><span>Name</span><span>Model ID</span><span>Context</span><span /></div>
              {models.map((entry, index) => {
                const called = entry.request_model || `model ${index + 1}`;
                return (
                  <div key={index} data-model-row={index} data-testid={`llm-provider-model-row-${entry.request_model}`} className="provider-models__row">
                    <input aria-label={`display name ${called}`} placeholder="Name" value={entry.display_name} onChange={(event) => updateModel(index, { display_name: event.target.value })} />
                    <ChoiceInput
                      aria-label={`request model ${called}`}
                      aria-invalid={Boolean(fieldErrors.models) && !entry.request_model.trim()}
                      placeholder="Model ID"
                      spellCheck={false}
                      value={entry.request_model}
                      choices={rowChoices(entry.request_model)}
                      onChange={(value) => updateModel(index, { request_model: value })}
                      onPick={(choice) => {
                        const known = presetModels.find((candidate) => candidate.request_model === choice.value);
                        if (known) updateModel(index, toDraft(known));
                      }}
                    />
                    <ChoiceInput aria-label={`context window ${called}`} placeholder="Unknown" value={entry.window} choices={WINDOWS} onChange={(value) => updateModel(index, { window: value })} />
                    <button type="button" className="ws-icon-button" aria-label={`Remove model ${called}`} title="Remove" onClick={() => removeModel(index)}><CloseIcon /></button>
                  </div>
                );
              })}
            </div>
          ) : null}
          {fieldErrors.models ? <p className="provider-form__note" data-tone="bad">{fieldErrors.models}</p> : null}
        </section>

        <details className="provider-form__card" open={advanced} onToggle={(event) => setAdvanced(event.currentTarget.open)}>
          <summary>Advanced options</summary>
          <Row label="Provider ID" error={fieldErrors.id}>
            <input aria-label="provider id" aria-invalid={Boolean(fieldErrors.id)} spellCheck={false} value={id} disabled={isEditing} onChange={(event) => setWrittenId(event.target.value)} />
          </Row>
          <Row label="Timeout (seconds)" error={fieldErrors.timeout}>
            <ChoiceInput aria-label="request timeout" aria-invalid={Boolean(fieldErrors.timeout)} inputMode="numeric" value={timeout} choices={TIMEOUTS} onChange={(value) => { invalidateDiscovery(); setTimeoutValue(value); }} />
          </Row>
          <Row label="Website URL">
            <ChoiceInput aria-label="website url" inputMode="url" placeholder="https://" value={websiteUrl} choices={preset ? [{ value: preset.website }] : []} onChange={setWebsiteUrl} />
          </Row>
          <Row label="Notes"><textarea aria-label="notes" value={notes} rows={2} onChange={(event) => setNotes(event.target.value)} /></Row>
          <details className="provider-form__config" open={configOpen} onToggle={(event) => setConfigOpen(event.currentTarget.open)}>
            <summary>Config</summary>
            <textarea
              aria-label="config"
              aria-invalid={Boolean(fieldErrors.config)}
              data-testid="llm-provider-config"
              spellCheck={false}
              rows={16}
              value={configText ?? JSON.stringify(payload, null, 2)}
              onChange={(event) => setConfigText(event.target.value)}
              onBlur={() => { if (configText !== null) showConfigProblem(applyConfig(configText)); }}
            />
            {fieldErrors.config ? (
              <div className="provider-form__line">
                <p className="provider-form__note" data-tone="bad">{fieldErrors.config}</p>
                <button type="button" className="ws-button" onClick={() => { setConfigText(null); showConfigProblem(null); }}>Discard edits</button>
              </div>
            ) : null}
          </details>
        </details>
      </div>
    </SettingsPage>
  );
}
