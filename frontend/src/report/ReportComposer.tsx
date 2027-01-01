import { useEffect, useRef, useState } from "react";
import { ContextUsageRing } from "../workbench/agent/ContextUsageRing";
import { AgentModelMenu } from "../workspace/agent/AgentModelMenu";
import { SendIcon, StopIcon } from "../workspace/icons";
import type { ContextPart } from "./ReportWorkspaceContext";
import { useReportModel } from "./useReportModel";
import "../workspace/agent/agentColumnComposer.css";
import "../workspace/agent/composerMenu.css";
import "./report.css";

/** Evidence the writer gets, and where on the page it is chosen. */
export interface EvidenceLink {
  label: string;
  onOpen: () => void;
}

export interface ReportComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  submitLabel: string;
  placeholder: string;
  contextParts: readonly ContextPart[];
  evidence?: readonly EvidenceLink[];
  allowEmptySubmit?: boolean;
  busy?: boolean;
  onStop?: () => void;
  disabled?: boolean;
  submitDisabled?: boolean;
  ariaLabel?: string;
  focusRequest?: number;
}

/**
 * Report-specific input surface. It shares the Agent's composer and model menu,
 * but its submit action is supplied by ReportView and can only create or revise
 * prose. It never calls Agent send or confirm actions.
 */
export function ReportComposer({
  value,
  onChange,
  onSubmit,
  submitLabel,
  placeholder,
  contextParts,
  evidence = [],
  allowEmptySubmit = false,
  busy = false,
  onStop,
  disabled = false,
  submitDisabled = false,
  ariaLabel = "Report instruction",
  focusRequest = 0,
}: ReportComposerProps) {
  const writer = useReportModel();
  const [draftingSeconds, setDraftingSeconds] = useState(0);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const used = contextParts.reduce((sum, part) => sum + part.tokens, 0);
  const total = writer.windowTokens;
  const canSubmit = !busy
    && !disabled
    && !submitDisabled
    && !writer.switching
    && (allowEmptySubmit || value.trim().length > 0);

  useEffect(() => {
    if (focusRequest <= 0 || disabled) return;
    textareaRef.current?.focus();
    textareaRef.current?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }, [disabled, focusRequest]);

  useEffect(() => {
    if (!busy) return undefined;
    const startedAt = Date.now();
    setDraftingSeconds(0);
    const clock = window.setInterval(() => setDraftingSeconds(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => window.clearInterval(clock);
  }, [busy]);

  return (
    <form
      data-testid="report-composer"
      className="ws-composer report-composer"
      onSubmit={(event) => {
        event.preventDefault();
        if (canSubmit) onSubmit();
      }}
    >
      <textarea
        ref={textareaRef}
        aria-label={ariaLabel}
        rows={2}
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            if (canSubmit) onSubmit();
          }
        }}
      />
      <div className="ws-composer__bar">
        {evidence.map((item) => (
          <button key={item.label} type="button" className="report-composer__evidence" title="Choose what the writer gets" onClick={item.onOpen}>
            {item.label}
          </button>
        ))}
        <span className="ws-composer__spacer" />
        {(busy || writer.switching) && (
          <span className="report-composer__status">
            <span role="status" aria-live="polite">{writer.switching ? "Switching model" : "Drafting"}</span>
            {busy && !writer.switching && <span aria-hidden="true">{` ${draftingSeconds}s`}</span>}
          </span>
        )}
        <ContextUsageRing
          used={used}
          remaining={total === null ? 0 : Math.max(0, total - used)}
          total={total}
          size={22}
          strokeWidth={4}
          breakdown={[...contextParts].sort((a, b) => b.tokens - a.tokens)}
        />
        <AgentModelMenu
          model={writer.model}
          options={writer.options}
          disabled={busy || writer.switching}
          onSelect={writer.select}
          onSettings={writer.changeSettings}
        />
        {busy && onStop ? (
          <button type="button" className="ws-composer__send ws-composer__send--stop" aria-label="Stop drafting" title="Stop drafting" onClick={onStop}>
            <StopIcon />
          </button>
        ) : (
          <button type="submit" className="ws-composer__send" aria-label={submitLabel} title={submitLabel} disabled={!canSubmit}>
            <SendIcon />
          </button>
        )}
      </div>
      {writer.error && <p role="alert" className="ws-composer__error">{writer.error}</p>}
    </form>
  );
}
