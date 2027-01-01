import { useEffect, useMemo, useState } from "react";
import { connectRunEvents, type RunProgressEvent } from "../../api";
import { statusClass } from "../../lineage/runRail/runFormat";
import type { BottomPanelContext } from "../registry/bottomPanelRegistry";
import { clockText, durationText, logAsText, summarizeRunLog, type LogStep } from "./runLog";
import "./logs.css";

/** What each step of a run did and how long it took: live while it runs, replayed from the saved log afterwards. */
export function LogsPanel(props: BottomPanelContext & { title?: string }) {
  return <RunLogs key={JSON.stringify([props.projectRoot, props.runId])} {...props} />;
}

type Connection = "open" | "lost" | "unsupported";

const STATE_NAMES: Record<LogStep["state"], string> = { running: "Running", done: "Done", blocked: "Stopped here" };

function stepSpan(step: LogStep): number | null {
  return step.startedAt !== null && step.endedAt !== null ? step.endedAt - step.startedAt : null;
}

function RunLogs({ runId, projectRoot, title }: BottomPanelContext & { title?: string }) {
  const [events, setEvents] = useState<RunProgressEvent[]>([]);
  const [connection, setConnection] = useState<Connection>("open");
  const [raw, setRaw] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!projectRoot) return undefined;
    if (typeof EventSource === "undefined") {
      setConnection("unsupported");
      return undefined;
    }
    return connectRunEvents(projectRoot, runId, {
      onProgress: (event) => setEvents((current) => [...current, event]),
      onError: () => setConnection("lost"),
    });
  }, [projectRoot, runId]);

  const log = useMemo(() => summarizeRunLog(events), [events]);
  const longest = Math.max(1, ...log.steps.map((step) => stepSpan(step) ?? 0));
  const status = log.terminal?.status ?? (events.length > 0 ? "running" : null);

  if (events.length === 0) {
    return (
      <p className="run-log__note" role="status" data-testid="bottom-panel-logs">
        {connection === "unsupported" ? "This browser cannot stream the run log."
          : connection === "lost" ? "No log was saved for this run."
            : "Waiting for events…"}
      </p>
    );
  }
  const total = log.startedAt !== null && log.endedAt !== null ? durationText(log.endedAt - log.startedAt) : null;
  const copy = () => {
    void navigator.clipboard?.writeText(logAsText(events)).then(() => setCopied(true), () => setCopied(false));
  };

  return (
    <section className="run-log" data-testid="bottom-panel-logs" aria-label="Run log">
      <header className="run-log__head">
        {title && <span className="run-log__title">{title}</span>}
        {status && <span className={statusClass(status)}>{status}</span>}
        <span>{[clockText(log.startedAt), total, `${log.steps.length} step${log.steps.length === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}</span>
        {log.terminal && status !== "completed" && <strong>{log.terminal.message}</strong>}
        {connection === "lost" && !log.terminal && <span role="alert">Connection lost. What follows may be missing.</span>}
        <span className="run-log__space" />
        <button type="button" className="run-log__action" aria-pressed={raw} onClick={() => setRaw(!raw)}>Raw events</button>
        <button type="button" className="run-log__action" onClick={copy}>{copied ? "Copied" : "Copy"}</button>
      </header>
      {raw ? <pre className="run-log__raw">{logAsText(events)}</pre> : (
        <ol className="run-log__steps">
          {log.steps.map((step) => {
            const span = stepSpan(step);
            return (
              <li key={step.key} data-state={step.state} data-testid={`log-step-${step.state}`}>
                <time>{clockText(step.startedAt)}</time>
                <span className="run-log__mark" role="img" aria-label={STATE_NAMES[step.state]} />
                <span className="run-log__label">{step.label}</span>
                <span className="run-log__message">{step.message}</span>
                <meter className="run-log__bar" min={0} max={longest} value={span ?? 0} aria-hidden="true" />
                <span className="run-log__time">{span === null ? "" : durationText(span)}</span>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
