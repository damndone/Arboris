import { useCallback, useEffect, useMemo, useState } from "react";
import { apiUrl, readResponse } from "../api";
import { useRunHistory } from "../lineage/runRail/useRunHistory";
import { useCompletedOperation } from "../workbench/agent/useCompletedOperation";
import { useForest } from "../workbench/ForestContext";
import { KeyResultText } from "./KeyResultText";
import { formulaText, runOverviews, type RunOverview } from "./runOverview";
import { mergeLedgers, timelineItems, type TimelineGroup, type TimelineItem } from "./timeline/projectTimeline";
import { summarizeTimeline, type Disclosure } from "./timeline/timelineEvents";
import { useFailureReasons } from "./useFailureReasons";
import { useOpenRun } from "./useOpenRun";
import "./timeline/timeline.css";

export { summarizeTimeline as timelineSummary };

async function readLedger(projectRoot: string, runId: string): Promise<Disclosure> {
  const path = `/runs/${encodeURIComponent(runId)}/analysis-disclosure?project_root=${encodeURIComponent(projectRoot)}`;
  return readResponse<Disclosure>(await fetch(apiUrl(path)));
}

export function useTimeline(projectRoot: string, runId: string) {
  const completedOperation = useCompletedOperation();
  const [value, setValue] = useState<Disclosure | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((n) => n + 1), []);
  const subject = `${projectRoot}\n${runId}`;
  // A different run starts empty; a refresh of the same run keeps the list
  // on screen until the new one arrives instead of flashing "Loading".
  const [shown, setShown] = useState(subject);
  if (shown !== subject) {
    setShown(subject);
    setValue(null);
  }
  useEffect(() => {
    let live = true;
    setError(null);
    if (runId.startsWith("draft:")) return;
    readLedger(projectRoot, runId)
      .then((result) => live && setValue(result))
      .catch((reason) => live && setError(reason instanceof Error ? reason.message : String(reason)));
    return () => {
      live = false;
    };
  }, [projectRoot, runId, revision, completedOperation]);
  return { value, error, refresh };
}

const timeFormat = new Intl.DateTimeFormat("en", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dayFormat = new Intl.DateTimeFormat("en", { month: "short", day: "numeric" });

function when(at: string | null): { label: string; day: string } {
  if (!at) return { label: "—", day: "" };
  const date = new Date(at);
  return { label: timeFormat.format(date), day: dayFormat.format(date) };
}

type Filter = "all" | "failed" | TimelineGroup;

const FILTERS: ReadonlyArray<[Filter, string]> = [
  ["all", "All"],
  ["models", "Models"],
  ["tests", "Tests"],
  ["descriptives", "Descriptives"],
  ["data", "Data changes"],
  ["failed", "Failed"],
];

function passes(item: TimelineItem, filter: Filter): boolean {
  return filter === "all" || (filter === "failed" ? item.failed : item.groups.includes(filter));
}

interface TimelinePanelProps {
  value: Pick<Disclosure, "entries" | "entries_omitted"> | null;
  error: string | null;
  onRefresh: () => void;
  runs?: readonly RunOverview[];
  /** The analysis on screen; with it, the list can be narrowed to that one. */
  activeRunId?: string | null;
  failure?: (runId: string) => { short: string; full: string } | null;
  onOpenRun?: (run: RunOverview) => void;
}

const NO_RUNS: readonly RunOverview[] = [];

export function TimelinePanel({ value, error, onRefresh, runs = NO_RUNS, activeRunId, failure, onOpenRun }: TimelinePanelProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const [onlyActive, setOnlyActive] = useState(false);
  const [withSystem, setWithSystem] = useState(false);
  const all = useMemo(() => timelineItems(value?.entries ?? [], runs), [value, runs]);
  if (error) {
    return (
      <div className="ws-timeline__note" role="alert">
        Could not load the history: {error}{" "}
        <button type="button" className="ws-timeline__retry" onClick={onRefresh}>Try again</button>
      </div>
    );
  }
  if (!value) return <p className="ws-timeline__note ui-wait" role="status">Loading analysis history…</p>;
  if (all.length === 0) return <p className="ws-timeline__note">Nothing has happened in this analysis yet.</p>;

  const inScope = all.filter((item) => !onlyActive || item.run?.runId === activeRunId || item.source?.runId === activeRunId);
  const systemCount = inScope.filter((item) => item.system).length;
  const listed = inScope.filter((item) => withSystem || !item.system);
  const items = listed.filter((item) => passes(item, filter));
  const omitted = value.entries_omitted;
  let lastDay = "";
  return (
    <section className="ws-timeline" aria-label="Analysis timeline">
      <div className="ws-timeline__bar">
        <div className="ws-chips" role="group" aria-label="Show">
          {FILTERS.map(([id, label]) => {
            const count = listed.filter((item) => passes(item, id)).length;
            return (count > 0 || id === filter) && (
              <button key={id} type="button" aria-pressed={filter === id} onClick={() => setFilter(id)}>
                {label} <small>{count}</small>
              </button>
            );
          })}
        </div>
        <span className="ws-timeline__space" />
        {activeRunId && runs.length > 1 && (
          <label><input type="checkbox" checked={onlyActive} onChange={() => setOnlyActive(!onlyActive)} />This analysis only</label>
        )}
        {systemCount > 0 && (
          <label><input type="checkbox" checked={withSystem} onChange={() => setWithSystem(!withSystem)} />System records ({systemCount})</label>
        )}
      </div>
      {items.length === 0 && <p className="ws-timeline__note">Nothing to show here.</p>}
      <ol className="ws-timeline__list">
        {items.map((item) => {
          const time = when(item.at);
          const showDay = time.day !== lastDay;
          lastDay = time.day;
          const reason = item.run && item.failed ? failure?.(item.run.runId) : null;
          return (
            <li key={item.id} className="ws-timeline__entry" data-failed={item.failed || undefined} data-system={item.system || undefined}>
              <time className="ws-timeline__time" dateTime={item.at ?? undefined} title={item.at ? new Date(item.at).toLocaleString("en") : undefined}>
                {showDay && <span className="ws-timeline__day">{time.day}</span>}
                {time.label}
              </time>
              <span className="ws-timeline__dot" aria-hidden="true" />
              <div className="ws-timeline__main">
                <p className="ws-timeline__what">
                  {item.title}
                  {item.run && <span className="ws-timeline__formula" title={formulaText(item.run)}>{formulaText(item.run, 3)}</span>}
                  {item.failed && <span className="ws-timeline__failed">Failed</span>}
                </p>
                {item.run?.result && <KeyResultText result={item.run.result} />}
                {reason && <span className="ws-timeline__reason" title={reason.full}>{reason.short}</span>}
                <TimelineDetails item={item} />
              </div>
              {item.run && onOpenRun && (item.run.runId === activeRunId
                ? <span className="ws-timeline__current">Showing</span>
                : <button type="button" className="ws-timeline__open" onClick={() => onOpenRun(item.run as RunOverview)}>{item.failed ? "Open" : "Show on map"}</button>)}
            </li>
          );
        })}
      </ol>
      {omitted > 0 && (
        <p className="ws-timeline__note">
          {omitted} earlier {omitted === 1 ? "entry is" : "entries are"} not shown.
        </p>
      )}
    </section>
  );
}

function TimelineDetails({ item }: { item: TimelineItem }) {
  const { entry, run, source } = item;
  const facts = [
    item.who,
    run && `Analysis ${run.number}`,
    source && `on Analysis ${source.number}`,
    run?.observations && `n = ${run.observations}`,
    run?.covariance && `SE: ${run.covariance}`,
  ].filter(Boolean).join(" · ");
  if (!entry) return <span className="ws-timeline__who">{facts}</span>;
  return (
    <details className="ws-timeline__details">
      <summary>
        <span className="ws-timeline__who">{facts}</span>
        <span className="ws-timeline__more">Details</span>
      </summary>
      <dl>
        <dt>Event</dt>
        <dd><code>{entry.what}</code></dd>
        <dt>Recorded by</dt>
        <dd>{entry.who}</dd>
        {entry.summary && (
          <>
            <dt>Record</dt>
            <dd><pre>{entry.summary}</pre></dd>
          </>
        )}
      </dl>
    </details>
  );
}

const LEDGERS_READ = 40;

/** The whole project's history: every analysis, and the records kept with the latest ones. */
export function ProjectTimeline({ projectRoot, runId, revision }: { projectRoot: string; runId: string; revision: unknown }) {
  const forest = useForest();
  const { runs, loading, error: runsError, refresh } = useRunHistory(projectRoot);
  const overviews = useMemo(() => runOverviews(runs, forest?.forest), [runs, forest?.forest]);
  const [ledgers, setLedgers] = useState<Disclosure[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const wanted = overviews.slice(0, LEDGERS_READ).map((run) => run.runId).join("\n");
  useEffect(() => refresh(), [refresh, revision]);
  useEffect(() => {
    if (loading) return undefined;
    let live = true;
    setError(null);
    Promise.all(wanted.split("\n").filter(Boolean).map((runId) => readLedger(projectRoot, runId)))
      .then((read) => live && setLedgers(read), (reason) => live && setError(reason instanceof Error ? reason.message : String(reason)));
    return () => {
      live = false;
    };
  }, [projectRoot, wanted, loading, attempt, revision]);
  const failure = useFailureReasons(projectRoot, overviews.filter((run) => run.status === "failed").map((run) => run.runId));
  const value = useMemo(() => ledgers && {
    entries: mergeLedgers(ledgers),
    entries_omitted: Math.max(0, ...ledgers.map((ledger) => ledger.entries_omitted)),
  }, [ledgers]);
  return (
    <>
      <TimelinePanel
        value={value}
        error={runsError?.message ?? error}
        onRefresh={() => { refresh(); setAttempt((n) => n + 1); }}
        runs={overviews}
        activeRunId={forest?.activeRunId ?? runId}
        failure={failure}
        onOpenRun={useOpenRun(projectRoot)}
      />
      {overviews.length > LEDGERS_READ && (
        <p className="ws-timeline__note">All {overviews.length} analyses are listed; other records come from the latest {LEDGERS_READ}.</p>
      )}
    </>
  );
}
