import { InfoHint } from "../theme/InfoHint";
import { humanize } from "../workbench/views/tableViewData";
import type { NotebookContextSlice } from "./contracts";

/**
 * The visible slice: what the agent actually saw, and what actually happened.
 *
 * This panel exists because "context compiled" is not evidence. Spec §12.4
 * requires every truncation to be recorded explicitly, and the calibration in
 * §12.3 is blunt: a single run holds 59 artifacts of which 5 get a detailed
 * summary. If the surface prints "5 of 5" — or prints nothing — the reader has
 * no way to notice that 36 `time_series_json` products never reached the
 * planner. Every number below is read from the packet; none is derived except
 * the omitted count, which is presentational subtraction.
 */

function shortHash(value: string): string {
  const separator = value.indexOf(":");
  if (separator === -1) return `${value.slice(0, 8)}…`;
  return `${value.slice(0, separator + 1)}${value.slice(separator + 1, separator + 9)}…`;
}

function eventName(eventType: string): string {
  return humanize(eventType.replace(/\/v\d+$/, "").replace(/\./g, " "));
}

export interface ContextSlicePanelProps {
  slice: NotebookContextSlice;
  resultBlind?: boolean;
}

export function ContextSlicePanel({ slice, resultBlind = false }: ContextSlicePanelProps) {
  const budget = slice.budget_report;
  const budgetUnit = budget.unit ?? "bytes";
  const omittedCount = slice.omissions.reduce(
    (total, omission) =>
      total + Math.max(0, omission.available_count - omission.included_count),
    0,
  );

  const sections = [...new Set([
    ...slice.omissions.map((entry) => entry.section),
    ...budget.sections.map((entry) => entry.section),
  ])];

  return (
    <section className="nb-context-slice" data-testid="context-slice-panel">
      <details className="nb-context-details" data-testid="context-evidence-details">
        <summary data-testid="context-evidence-summary">
          <span>What the planner saw</span>
          <span>{`${slice.trace.length} recorded event${slice.trace.length === 1 ? "" : "s"} · ${omittedCount} omitted item${omittedCount === 1 ? "" : "s"}`}</span>
        </summary>

        <div className="nb-context-details-body">
          <div className="nb-table-scroll">
            <table className="nb-context-table" data-testid="context-budget-report">
              <thead>
                <tr>
                  <th scope="col">
                    Section{" "}
                    {resultBlind ? (
                      <InfoHint label="About these counts">
                        They describe the evidence before fitted results, post-fit diagnostics, paired sample
                        values and unclassified memory lessons are withheld from a new comparison.
                      </InfoHint>
                    ) : null}
                  </th>
                  <th scope="col">Included</th>
                  <th scope="col">Left out</th>
                  <th scope="col">{`Size used (${budgetUnit})`}</th>
                </tr>
              </thead>
              <tbody>
                {sections.map((name) => {
                  const omission = slice.omissions.find((entry) => entry.section === name);
                  const used = budget.sections.find((entry) => entry.section === name);
                  return (
                    <tr key={name} data-section={name} data-testid={omission ? `context-omission-${name}` : undefined}>
                      <th scope="row" title={name}>
                        {humanize(name)}
                        {omission ? <small title={omission.reason}>{humanize(omission.reason)}</small> : null}
                      </th>
                      <td>{omission ? `${omission.included_count} of ${omission.available_count}` : "All"}</td>
                      <td>
                        {omission ? omission.available_count - omission.included_count : 0}
                        {omission?.omitted_by_type.map((entry) => (
                          <small key={entry.artifact_type} title={entry.artifact_type}>
                            {`${entry.count} ${humanize(entry.artifact_type).toLowerCase()}`}
                          </small>
                        ))}
                      </td>
                      <td>{used ? `${used.used_bytes.toLocaleString("en-US")} / ${used.budget_bytes.toLocaleString("en-US")}` : "\u2013"}</td>
                    </tr>
                  );
                })}
              </tbody>
              <tfoot>
                <tr>
                  <th scope="row">Total</th>
                  <td />
                  <td>{omittedCount}</td>
                  <td>{`${budget.total_used_bytes.toLocaleString("en-US")} / ${budget.total_budget_bytes.toLocaleString("en-US")}`}</td>
                </tr>
              </tfoot>
            </table>
          </div>

          <details className="nb-context-fold">
            <summary>Decision chain <span>{slice.trace.length}</span></summary>
            <ol className="nb-context-trace">
              {slice.trace.map((event) => (
                <li key={event.event_id} data-testid={`trace-event-${event.event_id}`} data-event-type={event.event_type}>
                  <span title={`${event.event_type} · ${event.occurred_at}`}>{`${event.sequence}. ${eventName(event.event_type)}`}</span>
                  <small title={event.summary}>{event.summary}</small>
                </li>
              ))}
            </ol>
          </details>

          <details className="nb-context-fold" data-testid="context-type-counts">
            <summary>Saved results by type <span>{slice.artifact_type_counts.length}</span></summary>
            <ul className="nb-context-counts">
              {slice.artifact_type_counts.map((entry) => (
                <li key={entry.artifact_type} title={entry.artifact_type}>
                  <span>{humanize(entry.artifact_type)}</span> <b>{entry.count}</b>
                </li>
              ))}
            </ul>
          </details>

          <details className="nb-context-fold" data-testid="context-source-manifest">
            <summary>Sources and identifiers <span>{slice.source_manifest.length}</span></summary>
            <ul className="nb-context-sources">
              <li data-testid="context-slice-identity">{`${slice.context_id} · ${slice.context_profile}`}</li>
              <li data-testid="context-slice-generation-hash" title={slice.generation_context_hash}>
                {`Content fingerprint ${shortHash(slice.generation_context_hash)}`}
              </li>
              <li data-testid="context-slice-freshness-hash" title={slice.freshness_dependency_fingerprint}>
                {`Freshness fingerprint ${shortHash(slice.freshness_dependency_fingerprint)} · checked before a run`}
              </li>
              {slice.source_manifest.map((entry) => (
                <li key={entry.source_ref}>
                  {`${entry.source_ref} · rev ${entry.revision} · ${entry.selection_reason}${
                    entry.never_truncated ? " · never truncated" : ""
                  }`}
                </li>
              ))}
            </ul>
          </details>
        </div>
      </details>
    </section>
  );
}
