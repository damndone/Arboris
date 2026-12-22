// v1.9.0 — Runs, in the bottom panel (design spec §8.3 #2). The classic run
// history rail as a table: the complete list, status and time; choosing a
// run opens it the way the rail did.

import { useNavigate, useSearchParams } from "react-router-dom";
import { useEffect, useMemo, useRef, useState } from "react";
import { useRailRefreshToken } from "../workbench/RailRefreshContext";
import { cancelRun, type RunSummary } from "../api";
import { useForest } from "../workbench/ForestContext";
import { useRunHistory } from "../lineage/runRail/useRunHistory";
import { formatRelativeTime, statusClass } from "../lineage/runRail/runFormat";

const STOP_REFRESH_MS = 3_000;

function contents(run: RunSummary): string {
  if (!run.y) return run.mode ?? "—";
  const predictors = (run.x ?? []).join(", ");
  return predictors ? `${run.y} on ${predictors}` : run.y;
}

export function RunsTable({ projectRoot }: { projectRoot: string }) {
  const { runs, loading, error, refresh } = useRunHistory(projectRoot);
  const refreshToken = useRailRefreshToken();
  const previousToken = useRef(refreshToken);
  useEffect(() => {
    if (previousToken.current === refreshToken) return;
    previousToken.current = refreshToken;
    refresh();
  }, [refreshToken, refresh]);
  const activeRunId = useForest()?.activeRunId ?? null;
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [stopping, setStopping] = useState<ReadonlySet<string>>(new Set());
  const [stopError, setStopError] = useState<string | null>(null);
  const sorted = useMemo(
    () =>
      runs
        .filter((run) => typeof run.run_id === "string" && run.run_id.length > 0)
        .sort((a, b) => (b.started_at ? Date.parse(b.started_at) : 0) - (a.started_at ? Date.parse(a.started_at) : 0)),
    [runs],
  );

  const open = (run: RunSummary) => {
    const params = new URLSearchParams({ project_root: projectRoot, tab: "lineage" });
    const view = searchParams.get("view");
    if (view) params.set("view", view);
    navigate(`/runs/${encodeURIComponent(run.run_id)}?${params.toString()}`);
  };

  useEffect(() => {
    if (stopping.size === 0) return;
    const stillRunning = new Set(
      sorted.filter((run) => stopping.has(run.run_id) && run.status === "running").map((run) => run.run_id),
    );
    if (stillRunning.size !== stopping.size) {
      setStopping(stillRunning);
      return;
    }
    const timer = window.setTimeout(refresh, STOP_REFRESH_MS);
    return () => window.clearTimeout(timer);
  }, [stopping, sorted, refresh]);

  const stop = async (run: RunSummary) => {
    setStopError(null);
    setStopping((current) => new Set(current).add(run.run_id));
    try {
      await cancelRun(projectRoot, run.run_id);
    } catch (failure) {
      setStopError(failure instanceof Error ? failure.message : String(failure));
      setStopping((current) => {
        const next = new Set(current);
        next.delete(run.run_id);
        return next;
      });
    } finally {
      refresh();
    }
  };

  if (error) return <p className="ws-runs__note" role="alert">Runs could not be loaded: {error.message}</p>;
  if (loading && sorted.length === 0) return <p className="ws-runs__note">Loading runs…</p>;
  if (sorted.length === 0) return <p className="ws-runs__note">No runs yet. Start one with New analysis.</p>;

  return (
    <div className="ws-runs">
      <p className="ws-runs__note">All {sorted.length} {sorted.length === 1 ? "run" : "runs"}</p>
      {stopError && <p className="ws-runs__note" role="alert">The run could not be stopped: {stopError}</p>}
      <table className="ws-runs__table">
        <thead>
          <tr>
            <th scope="col">Run</th>
            <th scope="col">Started</th>
            <th scope="col">Contains</th>
            <th scope="col">Status</th>
            <th scope="col"><span className="ws-visually-hidden">Open</span></th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((run, index) => {
            const active = run.run_id === activeRunId;
            return (
              <tr key={run.run_id} aria-current={active ? "true" : undefined} data-testid={`ws-run-${run.run_id}`}>
                <td className="ws-runs__id">Analysis {sorted.length - index}<details><summary>Source</summary><span>{run.run_id}</span></details></td>
                <td title={run.started_at ?? undefined}>{formatRelativeTime(run.started_at)}</td>
                <td className="ws-runs__contents">{contents(run)}</td>
                <td><span className={statusClass(run.status)}>{run.status ?? "unknown"}</span></td>
                <td className="ws-runs__action">
                  {run.status === "running" && (
                    <button
                      type="button"
                      className="ws-runs__open ws-runs__stop"
                      disabled={stopping.has(run.run_id)}
                      onClick={() => void stop(run)}
                    >
                      {stopping.has(run.run_id) ? "Stopping…" : "Stop"}
                    </button>
                  )}
                  {active ? (
                    <span className="ws-runs__current">Showing</span>
                  ) : (
                    <button type="button" className="ws-runs__open" onClick={() => open(run)}>
                      Show on map
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
