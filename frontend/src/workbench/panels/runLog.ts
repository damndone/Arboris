import type { RunProgressEvent } from "../../api";
import { humanize } from "../views/tableViewData";

export interface LogStep {
  key: string;
  label: string;
  message: string;
  state: "running" | "done" | "blocked";
  startedAt: number | null;
  endedAt: number | null;
}

export interface RunLog {
  steps: LogStep[];
  startedAt: number | null;
  endedAt: number | null;
  /** The run's last word once it ends. */
  terminal: { status: string; message: string } | null;
}

const STEP_LABELS: Readonly<Record<string, string>> = { y_type: "Outcome type", model_check: "Model columns" };

function moment(event: RunProgressEvent): number | null {
  const at = Date.parse(event.timestamp ?? "");
  return Number.isNaN(at) ? null : at;
}

/** One row per step: its start and end joined, with the message that says what came out. */
export function summarizeRunLog(events: readonly RunProgressEvent[]): RunLog {
  const steps: LogStep[] = [];
  let terminal: RunLog["terminal"] = null;
  for (const event of events) {
    const at = moment(event);
    if (event.event.startsWith("workflow_")) {
      terminal = { status: event.status ?? event.event.slice("workflow_".length), message: event.message };
      continue;
    }
    const name = event.step ?? "";
    const open = [...steps].reverse().find((step) => step.key.startsWith(`${name}:`) && step.state === "running");
    if (event.event === "step_start" || !open) {
      const state = event.event === "step_start" ? "running" : event.event === "step_blocked" ? "blocked" : "done";
      steps.push({
        key: `${name}:${steps.length}`,
        label: STEP_LABELS[name] ?? humanize(name),
        message: event.message,
        state,
        startedAt: at,
        endedAt: state === "running" ? null : at,
      });
      continue;
    }
    open.message = event.message;
    open.state = event.event === "step_blocked" ? "blocked" : "done";
    open.endedAt = at;
  }
  const times = events.map(moment).filter((at): at is number => at !== null);
  return {
    steps,
    startedAt: times[0] ?? null,
    endedAt: terminal ? times[times.length - 1] ?? null : null,
    terminal,
  };
}

/** "8 ms", "1.2 s", "3 min 05 s". */
export function durationText(milliseconds: number): string {
  if (milliseconds < 1000) return `${Math.max(0, Math.round(milliseconds))} ms`;
  const seconds = milliseconds / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, "0")} s`;
}

const CLOCK = new Intl.DateTimeFormat("en", { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });

/** The event's own time, in the reader's time zone. */
export function clockText(at: number | null): string {
  return at === null ? "—" : CLOCK.format(at);
}

/** The log as plain text, for a bug report or a methods note. */
export function logAsText(events: readonly RunProgressEvent[]): string {
  return events.map((event) => [event.timestamp, event.event, event.step, event.message].filter(Boolean).join("  ")).join("\n");
}
