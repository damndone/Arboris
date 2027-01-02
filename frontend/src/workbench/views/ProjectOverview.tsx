import { useMemo, type ReactNode } from "react";
import { formatRelativeTime, statusClass } from "../../lineage/runRail/runFormat";
import { useRunHistory } from "../../lineage/runRail/useRunHistory";
import { KeyResultText } from "../../workspace/KeyResultText";
import { datasetOverviews, formulaText, runOverviews, type RunOverview } from "../../workspace/runOverview";
import { useFailureReasons } from "../../workspace/useFailureReasons";
import { useOpenRun } from "../../workspace/useOpenRun";
import type { ForestViewModel } from "../../lineage/api/graphViewTypes";

const RECENT_SHOWN = 6;

function counted(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** The project at a glance: its counts, the newest result, what ran before it, and the data behind it. What follows waits for it, so nothing on the page moves once shown. */
export function ProjectOverview({ projectRoot, forest, children }: { projectRoot: string; forest: ForestViewModel; children: ReactNode }) {
  const { runs, loading, error } = useRunHistory(projectRoot);
  const analyses = useMemo(() => runOverviews(runs, forest), [runs, forest]);
  const datasets = useMemo(() => datasetOverviews(forest), [forest]);
  const openRun = useOpenRun(projectRoot);
  const failed = analyses.filter((run) => run.status === "failed");
  const failure = useFailureReasons(projectRoot, failed.map((run) => run.runId));

  if (error) return <><p role="alert" className="home__error">Analyses could not be loaded: {error.message}</p>{children}</>;
  if (analyses.length === 0) return loading ? <p className="home__note ui-wait" role="status">Loading analyses…</p> : <>{children}</>;

  const latest = analyses.find((run) => run.model) ?? analyses[0];
  const recent = analyses.filter((run) => run !== latest).slice(0, RECENT_SHOWN);
  const running = analyses.filter((run) => run.status === "running").length;
  const facts: Array<[string, string]> = [
    ["Analyses", String(analyses.length)],
    ["Model types", String(new Set(analyses.flatMap((run) => run.model ?? [])).size)],
    ["Outcomes", String(new Set(analyses.flatMap((run) => run.outcome ?? [])).size)],
    ["Datasets", String(datasets.length)],
    ...(running > 0 ? [["Running", String(running)] as [string, string]] : []),
    ["Failed", String(failed.length)],
    ["Last run", formatRelativeTime(analyses[0].startedAt)],
  ];
  const newestUsing = (runIds: readonly string[]): RunOverview | undefined => analyses.find((run) => runIds.includes(run.runId));

  return (
    <>
      <dl className="home-facts" data-testid="workbench-home-facts">
        {facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>

      <section className="home__section" aria-labelledby="home-latest-title">
        <h2 id="home-latest-title">Latest result</h2>
        <article className="home-latest" data-testid="workbench-home-latest">
          <div className="home-latest__head">
            <h3>{latest.model ?? `Analysis ${latest.number}`}</h3>
            <span className={statusClass(latest.status)}>{latest.status}</span>
            <time dateTime={latest.startedAt ?? undefined}>{formatRelativeTime(latest.startedAt)}</time>
          </div>
          <p>{formulaText(latest)}</p>
          {latest.result && <div className="home-latest__result"><KeyResultText result={latest.result} /></div>}
          <span className="home__note">
            {[`Analysis ${latest.number}`, latest.observations && `n = ${latest.observations}`, latest.covariance && `SE: ${latest.covariance}`].filter(Boolean).join(" · ")}
          </span>
          <div className="home-latest__actions">
            <button type="button" className="ws-button" onClick={() => openRun(latest)}>Show on map</button>
            <button type="button" className="ws-button" onClick={() => openRun(latest, "table")}>Tables</button>
            <button type="button" className="ws-button" onClick={() => openRun(latest, "report")}>Report</button>
          </div>
        </article>
      </section>

      {recent.length > 0 && (
        <section className="home__section" aria-labelledby="home-recent-title">
          <h2 id="home-recent-title">Earlier analyses</h2>
          <ul className="home-runs" data-testid="workbench-home-runs">
            {recent.map((run) => {
              const reason = run.status === "failed" ? failure(run.runId) : null;
              return (
                <li key={run.runId}>
                  <button type="button" onClick={() => openRun(run)} title={formulaText(run)}>
                    <span className="home-runs__what">
                      <strong>{run.model ?? `Analysis ${run.number}`}</strong>
                      <span>{formulaText(run, 3)}</span>
                    </span>
                    <span className="home-runs__result">
                      {run.result ? <KeyResultText result={run.result} />
                        : reason ? <span className="home__error" title={reason.full}>{reason.short}</span>
                          : <span className={statusClass(run.status)}>{run.status}</span>}
                    </span>
                    <time dateTime={run.startedAt ?? undefined}>{formatRelativeTime(run.startedAt)}</time>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {datasets.length > 0 && (
        <section className="home__section" aria-labelledby="home-data-title">
          <h2 id="home-data-title">Data</h2>
          <ul className="home-projects" data-testid="workbench-home-datasets">
            {datasets.map((dataset) => {
              const user = newestUsing(dataset.runIds);
              return (
                <li key={dataset.nodeKey}>
                  <button type="button" className="home-project" disabled={!user} onClick={() => user && openRun(user, "data")} title={dataset.name}>
                    <strong>{dataset.name}</strong>
                    <span className="home-project__folder">{dataset.size}</span>
                    <span className="home-project__time">Used by {counted(dataset.runIds.length, "analysis", "analyses")}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {children}
    </>
  );
}
