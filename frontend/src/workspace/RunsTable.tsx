import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { useRailRefreshToken } from "../workbench/RailRefreshContext";
import { cancelRun } from "../api";
import { humanize } from "../workbench/views/tableViewData";
import { useForest } from "../workbench/ForestContext";
import { useRunHistory } from "../lineage/runRail/useRunHistory";
import { formatRelativeTime, statusClass } from "../lineage/runRail/runFormat";
import { KeyResultText } from "./KeyResultText";
import { formulaText, runOverviews, type RunOverview } from "./runOverview";
import { useFailureReasons } from "./useFailureReasons";
import { useOpenRun } from "./useOpenRun";

const STOP_REFRESH_MS = 3_000;

const SEARCH_FROM = 9;

function matches(run: RunOverview, query: string): boolean {
  const text = [`analysis ${run.number}`, run.model, run.outcome, ...run.predictors, run.runId].join(" ").toLowerCase();
  return query.toLowerCase().split(/\s+/).every((word) => text.includes(word));
}

/** The project's analyses: what each one estimated, how it ended, and a way to open it. */
export function RunsTable({ projectRoot, runId }: { projectRoot: string; runId?: string }) {
  const { runs, loading, error, refresh } = useRunHistory(projectRoot);
  const refreshToken = useRailRefreshToken();
  const previousToken = useRef(refreshToken);
  useEffect(() => {
    if (previousToken.current === refreshToken) return;
    previousToken.current = refreshToken;
    refresh();
  }, [refreshToken, refresh]);
  const forest = useForest();
  const activeRunId = forest?.activeRunId ?? runId ?? null;
  const [stopping, setStopping] = useState<ReadonlySet<string>>(new Set());
  const [stopError, setStopError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<string | null>(forest ? null : runId ?? null);
  const sorted = useMemo(() => runOverviews(runs, forest?.forest), [runs, forest?.forest]);
  const failure = useFailureReasons(projectRoot, sorted.filter((run) => run.status === "failed").map((run) => run.runId));
  const statuses = useMemo(() => {
    const counts = new Map<string, number>();
    for (const run of sorted) counts.set(run.status, (counts.get(run.status) ?? 0) + 1);
    return [...counts];
  }, [sorted]);
  const shown = sorted.filter((run) => (status === null || run.status === status) && matches(run, query.trim()));

  const open = useOpenRun(projectRoot);

  useEffect(() => {
    if (stopping.size === 0) return;
    const stillRunning = new Set(
      sorted.filter((run) => stopping.has(run.runId) && run.status === "running").map((run) => run.runId),
    );
    if (stillRunning.size !== stopping.size) {
      setStopping(stillRunning);
      return;
    }
    const timer = window.setTimeout(refresh, STOP_REFRESH_MS);
    return () => window.clearTimeout(timer);
  }, [stopping, sorted, refresh]);

  const stop = async (run: RunOverview) => {
    setStopError(null);
    setStopping((current) => new Set(current).add(run.runId));
    try {
      await cancelRun(projectRoot, run.runId);
    } catch (failure) {
      setStopError(failure instanceof Error ? failure.message : String(failure));
      setStopping((current) => {
        const next = new Set(current);
        next.delete(run.runId);
        return next;
      });
    } finally {
      refresh();
    }
  };

  if (error) return <p className="ws-runs__note" role="alert">Runs could not be loaded: {error.message}</p>;
  if (loading && sorted.length === 0) return <p className="ws-runs__note ui-wait">Loading runs…</p>;
  if (sorted.length === 0) return <p className="ws-runs__note">No runs yet. Start one with New analysis.</p>;

  return (
    <div className="ws-runs">
      <div className="ws-runs__bar">
        <div className="ws-chips" role="group" aria-label="Show">
          <button type="button" aria-pressed={status === null} onClick={() => setStatus(null)}>All <small>{sorted.length}</small></button>
          {statuses.length > 1 && statuses.map(([name, count]) => (
            <button key={name} type="button" aria-pressed={status === name} onClick={() => setStatus(name)}>{humanize(name)} <small>{count}</small></button>
          ))}
        </div>
        {sorted.length >= SEARCH_FROM && (
          <input type="search" aria-label="Find a run" placeholder="Find by model or variable" value={query} onChange={(event) => setQuery(event.target.value)} />
        )}
      </div>
      {stopError && <p className="ws-runs__note" role="alert">The run could not be stopped: {stopError}</p>}
      {shown.length === 0 ? <p className="ws-runs__note">No run matches.</p> : (
        <table className="ws-runs__table">
          <thead>
            <tr>
              <th scope="col">Run</th>
              <th scope="col">Model</th>
              <th scope="col" title="The first listed predictor that has a saved coefficient, with its interval">Key result</th>
              <th scope="col" className="ws-runs__n">n</th>
              <th scope="col">Started</th>
              <th scope="col">Status</th>
              <th scope="col"><span className="ws-visually-hidden">Open</span></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((run) => {
              const active = run.runId === activeRunId;
              const reason = run.status === "failed" ? failure(run.runId) : null;
              const showsDetails = expanded === run.runId;
              return (
                <Fragment key={run.runId}>
                  <tr aria-current={active ? "true" : undefined} data-testid={`ws-run-${run.runId}`}>
                    <td>
                      <button type="button" className="ws-runs__toggle" aria-expanded={showsDetails} onClick={() => setExpanded(showsDetails ? null : run.runId)}>
                        Analysis {run.number}
                      </button>
                    </td>
                    <td className="ws-runs__model">
                      {run.model && <strong>{run.model}</strong>}
                      <span title={formulaText(run)}>{formulaText(run, 4)}</span>
                    </td>
                    <td>
                      {run.result ? <KeyResultText result={run.result} />
                        : reason ? <span className="ws-runs__reason" title={reason.full}>{reason.short}</span> : "—"}
                    </td>
                    <td className="ws-runs__n">{run.observations ?? "—"}</td>
                    <td className="ws-runs__when" title={run.startedAt ? new Date(run.startedAt).toLocaleString("en") : undefined}>{formatRelativeTime(run.startedAt)}</td>
                    <td><span className={statusClass(run.status)}>{run.status}</span></td>
                    <td className="ws-runs__action">
                      {run.status === "running" && (
                        <button
                          type="button"
                          className="ws-runs__open ws-runs__stop"
                          disabled={stopping.has(run.runId)}
                          onClick={() => void stop(run)}
                        >
                          {stopping.has(run.runId) ? "Stopping…" : "Stop"}
                        </button>
                      )}
                      {active ? (
                        <span className="ws-runs__current">Showing</span>
                      ) : (
                        <button type="button" className="ws-runs__open" onClick={() => open(run)}>
                          {run.status === "failed" ? "Open" : "Show on map"}
                        </button>
                      )}
                    </td>
                  </tr>
                  {showsDetails && (
                    <tr className="ws-runs__details">
                      <td colSpan={7}>
                        <dl>
                          {run.predictors.length > 0 && <><dt>Predictors</dt><dd>{run.predictors.join(", ")}</dd></>}
                          {run.covariance && <><dt>Standard errors</dt><dd>{run.covariance}</dd></>}
                          {reason && <><dt>Why it failed</dt><dd><pre>{reason.full}</pre></dd></>}
                          <dt>Run ID</dt><dd><code>{run.runId}</code></dd>
                        </dl>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
