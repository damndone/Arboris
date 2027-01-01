import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { ForestViewModel } from "../lineage/api/graphViewTypes";
import { shortRunId } from "../lineage/runRail/runFormat";
import "./runVersionPicker.css";

/** The models a run estimated, as the graph names them; null when it has none. */
export function runModelName(forest: ForestViewModel | null | undefined, runId: string): string | null {
  const titles = (forest?.nodes ?? [])
    .filter((node) => node.kind === "model" && !node.isDraft && node.runs.includes(runId))
    .map((node) => node.title.replace(/ \(primary\)$/, ""));
  const [first, ...others] = [...new Set(titles)];
  if (!first) return null;
  return others.length > 0 ? `${first} +${others.length}` : first;
}

const TIME = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

function startedText(forest: ForestViewModel | null | undefined, runId: string): string | null {
  const started = new Date(forest?.heads?.find((head) => head.runId === runId)?.createdAt ?? "");
  return Number.isNaN(started.getTime()) ? null : TIME.format(started);
}

interface RunVersionPickerProps {
  forest: ForestViewModel | null | undefined;
  /** Newest first. */
  runIds: readonly string[];
  activeRunId: string | null;
  label: string;
  subject: string;
  testId: string;
  className?: string;
  itemTestId?: (runId: string) => string;
  onPick: (runId: string) => void;
  children?: ReactNode;
}

export function RunVersionPicker({ forest, runIds, activeRunId, label, subject, testId, className = "", itemTestId, onPick, children }: RunVersionPickerProps): ReactNode {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const at = activeRunId ? runIds.indexOf(activeRunId) : -1;
  const items = () => Array.from(menu.current?.querySelectorAll<HTMLButtonElement>("button") ?? []);

  useEffect(() => {
    if (!open) return undefined;
    const all = items();
    (all.find((item) => item.getAttribute("aria-pressed") === "true") ?? all[0])?.focus();
    const outside = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside, true);
    return () => document.removeEventListener("pointerdown", outside, true);
  }, [open]);

  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Tab") return setOpen(false);
    const all = items();
    const here = all.indexOf(document.activeElement as HTMLButtonElement);
    const next = { ArrowDown: here + 1, ArrowUp: here - 1 + all.length, Home: 0, End: all.length - 1 }[event.key];
    if (event.key !== "Escape" && next === undefined) return;
    event.preventDefault();
    event.stopPropagation();
    if (next === undefined) close();
    else all[next % all.length]?.focus();
  };
  const step = (by: number, name: string, path: string) => (
    <button
      type="button"
      className="wb-run-version-picker__step"
      aria-label={name}
      title={name}
      disabled={at < 0 || runIds[at + by] === undefined}
      onClick={() => onPick(runIds[at + by])}
    >
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d={path} /></svg>
    </button>
  );
  const name = (runId: string) => runModelName(forest, runId) ?? shortRunId(runId);
  const time = activeRunId ? startedText(forest, activeRunId) : null;

  return (
    <nav ref={root} data-testid={testId} className={`wb-run-version-picker ${className}`} aria-label={label}>
      <div className="wb-run-version-picker__control">
        {step(1, "Older version", "M10 3.5 5.5 8l4.5 4.5")}
        <button
          ref={trigger}
          type="button"
          className="wb-run-version-picker__trigger"
          aria-haspopup="true"
          aria-expanded={open}
          aria-label={`Choose a version${at >= 0 ? `, showing ${name(runIds[at])}` : ""}`}
          title={activeRunId ?? undefined}
          onClick={() => setOpen((shown) => !shown)}
        >
          <span className="wb-run-version-picker__name">{at >= 0 ? name(runIds[at]) : "Choose a version"}</span>
          {time && <span className="wb-run-version-picker__time">{time}</span>}
          {activeRunId && time && <span className="wb-run-version-picker__time">{shortRunId(activeRunId)}</span>}
          {at >= 0 && <span className="wb-run-version-picker__count">{runIds.length - at}/{runIds.length}</span>}
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4.5 6.5 3.5 3.5 3.5-3.5" /></svg>
        </button>
        {step(-1, "Newer version", "M6 3.5 10.5 8 6 12.5")}
        <div ref={menu} className="wb-run-version-picker__menu" hidden={!open} onKeyDown={onKeyDown}>
          {runIds.map((runId, index) => (
            <button
              key={runId}
              type="button"
              className="wb-run-version-picker__button"
              data-testid={itemTestId?.(runId)}
              aria-pressed={runId === activeRunId}
              aria-label={`Show ${subject} for run ${runId}, ${name(runId)}`}
              title={runId}
              onClick={() => { close(); onPick(runId); }}
            >
              <span className="wb-run-version-picker__count">{runIds.length - index}</span>
              <span className="wb-run-version-picker__name">{name(runId)}</span>
              <span className="wb-run-version-picker__time">{[startedText(forest, runId), shortRunId(runId)].filter(Boolean).join(" · ")}</span>
            </button>
          ))}
        </div>
      </div>
      {children}
    </nav>
  );
}
