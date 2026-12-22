import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { ApiError, createProject } from "../api";
import { fetchLlmConfig } from "../llm/llmApi";
import type { LlmConfigInfo } from "../llm/llmTypes";
import { FolderIcon, SendIcon, StopIcon } from "../workspace/icons";
import { sendLauncherTurn } from "./launcherAgentApi";
import type { LauncherMessage, LauncherProjectProposal } from "./launcherAgentApi";
import "./launcher.css";

const MAX_HISTORY_MESSAGES = 40;
const MAX_COMPOSER_HEIGHT_PX = 200;

type ProposalState = "pending" | "creating" | "declined" | "created";

interface ProposalEntry {
  proposal: LauncherProjectProposal;
  parent: string;
  state: ProposalState;
  error: string | null;
}

type Entry =
  | { kind: "user"; text: string }
  | { kind: "assistant"; text: string; proposal: ProposalEntry | null }
  | { kind: "stopped" }
  | { kind: "error"; text: string };

interface LauncherAgentProps {
  onOpenSettings: () => void;
  onProjectCreated: (projectRoot: string) => void;
}

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `[HTTP ${error.status}] ${error.message}`;
  if (error instanceof Error) return error.message;
  return "The request failed";
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

function modelLabel(model: string | null | undefined): string {
  return (model ?? "").split("/").filter(Boolean).pop() ?? "";
}

function launcherHistory(entries: Entry[]): LauncherMessage[] {
  const history: LauncherMessage[] = [];
  for (const entry of entries) {
    if (entry.kind === "user") history.push({ role: "user", content: entry.text });
    if (entry.kind === "assistant") {
      const proposed = entry.proposal
        ? `Proposed project.create at ${entry.proposal.proposal.project_root} (${entry.proposal.state}).`
        : "";
      const content = [entry.text, proposed].filter(Boolean).join("\n");
      if (content) history.push({ role: "assistant", content });
    }
  }
  return history.slice(-MAX_HISTORY_MESSAGES);
}

export function LauncherAgent({ onOpenSettings, onProjectCreated }: LauncherAgentProps) {
  const [config, setConfig] = useState<LlmConfigInfo | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const transcriptEndRef = useRef<HTMLLIElement | null>(null);

  useEffect(() => {
    let live = true;
    fetchLlmConfig()
      .then((info) => live && setConfig(info))
      .catch((error: unknown) => live && setConfigError(errorText(error)));
    return () => {
      live = false;
      abortRef.current?.abort();
    };
  }, []);

  useLayoutEffect(() => {
    const field = composerRef.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, MAX_COMPOSER_HEIGHT_PX)}px`;
  }, [draft]);

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [entries.length, busy]);

  const ready = Boolean(config?.configured);

  function updateProposal(index: number, change: Partial<ProposalEntry>) {
    setEntries((current) => current.map((entry, position) => (
      position === index && entry.kind === "assistant" && entry.proposal
        ? { ...entry, proposal: { ...entry.proposal, ...change } }
        : entry
    )));
  }

  async function send(event?: FormEvent) {
    event?.preventDefault();
    const text = draft.trim();
    if (!text || busy || !ready) return;
    const next: Entry[] = [
      ...entries.map((entry): Entry => (
        entry.kind === "assistant" && entry.proposal?.state === "pending"
          ? { ...entry, proposal: { ...entry.proposal, state: "declined" } }
          : entry
      )),
      { kind: "user", text },
    ];
    setEntries(next);
    setDraft("");
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const reply = await sendLauncherTurn(launcherHistory(next), controller.signal);
      setEntries((current) => [...current, {
        kind: "assistant",
        text: reply.reply,
        proposal: reply.proposal
          ? { proposal: reply.proposal, parent: reply.proposal.parent, state: "pending", error: null }
          : null,
      }]);
    } catch (error) {
      setEntries((current) => [...current, isAbort(error) ? { kind: "stopped" } : { kind: "error", text: errorText(error) }]);
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      setBusy(false);
      composerRef.current?.focus();
    }
  }

  async function approve(index: number, entry: ProposalEntry) {
    updateProposal(index, { state: "creating", error: null });
    try {
      const result = await createProject(entry.parent.trim(), entry.proposal.name);
      updateProposal(index, { state: "created" });
      onProjectCreated(result.project_root);
    } catch (error) {
      updateProposal(index, { state: "pending", error: errorText(error) });
    }
  }

  function onComposerKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  }

  return (
    <section className="launcher-agent" aria-label="Agent" data-active={entries.length > 0 || undefined}>
      {entries.length > 0 ? (
        <ol className="launcher-thread" aria-live="polite">
          {entries.map((entry, index) => (
            <li key={index} className={`launcher-thread__entry launcher-thread__entry--${entry.kind}`}>
              {(entry.kind === "user" || entry.kind === "assistant") && entry.text ? <p>{entry.text}</p> : null}
              {entry.kind === "stopped" ? <p role="status">Stopped</p> : null}
              {entry.kind === "error" ? <p className="launcher-notice" role="alert">{entry.text}</p> : null}
              {entry.kind === "assistant" && entry.proposal ? (
                <ProposalCard
                  entry={entry.proposal}
                  onParent={(parent) => updateProposal(index, { parent })}
                  onApprove={() => approve(index, entry.proposal as ProposalEntry)}
                  onDecline={() => updateProposal(index, { state: "declined" })}
                />
              ) : null}
            </li>
          ))}
          {busy ? (
            <li className="launcher-thread__entry launcher-thread__entry--working" role="status">
              <span className="launcher-dots" aria-hidden="true"><span /><span /><span /></span>
              <span className="visually-hidden">Working…</span>
            </li>
          ) : null}
          <li ref={transcriptEndRef} className="launcher-thread__end" aria-hidden="true" />
        </ol>
      ) : null}
      <form className="launcher-composer" data-disabled={!ready || undefined} onSubmit={send}>
        <textarea
          ref={composerRef}
          aria-label="Message the Agent"
          placeholder="Ask the Agent"
          rows={1}
          value={draft}
          disabled={!ready}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onComposerKey}
        />
        <div className="launcher-composer__bar">
          {config && ready ? (
            <button type="button" className="launcher-composer__model" title={config.model ?? undefined} onClick={onOpenSettings}>
              {modelLabel(config.model)}
            </button>
          ) : config || configError ? (
            <button type="button" className="launcher-composer__model launcher-composer__model--setup" onClick={onOpenSettings}>
              Set up a model
            </button>
          ) : <span />}
          {busy ? (
            <button type="button" className="launcher-composer__send" aria-label="Stop" title="Stop" onClick={() => abortRef.current?.abort()}>
              <StopIcon />
            </button>
          ) : (
            <button type="submit" className="launcher-composer__send" aria-label="Send" title="Send" disabled={!ready || !draft.trim()}>
              <SendIcon />
            </button>
          )}
        </div>
      </form>
      {configError ? <p className="launcher-notice" role="alert">{configError}</p> : null}
    </section>
  );
}

function ProposalCard({ entry, onParent, onApprove, onDecline }: {
  entry: ProposalEntry;
  onParent: (parent: string) => void;
  onApprove: () => void;
  onDecline: () => void;
}) {
  const open = entry.state === "pending" || entry.state === "creating";
  return (
    <div className="launcher-proposal" role="group" aria-label="New project" data-state={entry.state}>
      <div className="launcher-proposal__head">
        <span className="launcher-proposal__icon"><FolderIcon /></span>
        <strong>{entry.proposal.name}</strong>
        {open ? null : <span className="launcher-proposal__state" role="status">{entry.state === "created" ? "Created" : "Declined"}</span>}
      </div>
      {open ? (
        <label className="launcher-proposal__folder">
          <span>Folder</span>
          <input
            type="text"
            aria-label="project folder"
            value={entry.parent}
            disabled={entry.state === "creating"}
            spellCheck={false}
            onChange={(event) => onParent(event.target.value)}
          />
        </label>
      ) : (
        <span className="launcher-proposal__path" title={entry.proposal.project_root}>{entry.parent}</span>
      )}
      {open ? (
        <div className="launcher-proposal__actions">
          <button type="button" disabled={entry.state === "creating"} onClick={onDecline}>Decline</button>
          <button type="button" data-variant="primary" disabled={entry.state === "creating" || !entry.parent.trim()} onClick={onApprove}>
            {entry.state === "creating" ? "Creating…" : "Create and open"}
          </button>
        </div>
      ) : null}
      {entry.error ? <p className="launcher-notice" role="alert">{entry.error}</p> : null}
    </div>
  );
}
