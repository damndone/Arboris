import { useEffect, useState } from "react";

import { apiUrl, readResponse, jsonInit } from "../api";
import type { Schema } from "../apiTypes";
import { InfoHint } from "../theme/InfoHint";

export type DisclosureLine = {
  at: string;
  who: string;
  status: string;
  what: string;
  categories: string[];
  summary: string;
};

export type AnalysisDisclosureValue = {
  run_id: string;
  counts: {
    inferential_tests: number;
    descriptive_analyses: number;
    models: number;
    data_changes: number;
    metadata_changes: number;
    run_deletions: number;
    failed_actions: number;
  };
  inferential_tests_by: Record<string, number>;
  changes: DisclosureLine[];
  entries: DisclosureLine[];
  entries_omitted: number;
  research_specifications?: Schema<"ResearchSpecificationSections">;
  settings: { include_in_exports: boolean; detail: "summary" | "full" };
};

async function fetchDisclosure(projectRoot: string, runId: string): Promise<AnalysisDisclosureValue> {
  const response = await fetch(
    apiUrl(`/runs/${encodeURIComponent(runId)}/analysis-disclosure?project_root=${encodeURIComponent(projectRoot)}`),
  );
  return readResponse<AnalysisDisclosureValue>(response);
}

async function saveSettings(
  projectRoot: string,
  settings: AnalysisDisclosureValue["settings"],
): Promise<AnalysisDisclosureValue["settings"]> {
  const response = await fetch(
    apiUrl(`/projects/report-disclosure?project_root=${encodeURIComponent(projectRoot)}`),
    jsonInit("PUT", settings),
  );
  return readResponse(response);
}

const when = (at: string) => at.slice(0, 16).replace("T", " ");

/** What else was done to this report's data, written by Workbench from the
 * analysis ledger -- never by the language model. */
export function AnalysisDisclosure({ projectRoot, runId }: { projectRoot?: string; runId: string | null }) {
  const [value, setValue] = useState<AnalysisDisclosureValue | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!projectRoot || !runId) return undefined;
    let cancelled = false;
    setValue(null);
    fetchDisclosure(projectRoot, runId)
      .then((loaded) => {
        if (!cancelled) setValue(loaded);
      })
      .catch((caught) => {
        if (!cancelled) setError(caught instanceof Error ? caught.message : "Could not load the analysis path");
      });
    return () => {
      cancelled = true;
    };
  }, [projectRoot, runId]);

  if (!projectRoot || !runId) return null;
  // Secondary to the report's own errors, so a note rather than an alert.
  if (error) {
    return (
      <div data-testid="analysis-disclosure-error" style={{ fontSize: "var(--text-small)", color: "var(--label-tertiary)" }}>
        Analysis path unavailable: {error}
      </div>
    );
  }
  if (!value) return null;

  async function update(settings: AnalysisDisclosureValue["settings"]) {
    if (!projectRoot || !runId) return;
    setSaving(true);
    setError(null);
    try {
      await saveSettings(projectRoot, settings);
      // The change is itself recorded; reload so the log shows it.
      setValue(await fetchDisclosure(projectRoot, runId));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not save the disclosure setting");
    } finally {
      setSaving(false);
    }
  }

  const { counts, settings } = value;
  const by = value.inferential_tests_by;
  const specifications = value.research_specifications;
  const totals: [string, number][] = [
    [`model${counts.models === 1 ? "" : "s"}`, counts.models],
    ["descriptive", counts.descriptive_analyses],
    [`data change${counts.data_changes === 1 ? "" : "s"}`, counts.data_changes],
    [`metadata change${counts.metadata_changes === 1 ? "" : "s"}`, counts.metadata_changes],
    [`run${counts.run_deletions === 1 ? "" : "s"} deleted`, counts.run_deletions],
  ];
  return (
    <section data-testid="analysis-disclosure" className="report-scope-summary">
      <strong>
        Analysis path
        <InfoHint label="About the analysis path">
          Everything done to this report’s data, written by Workbench from the analysis ledger and never by the AI. Every test is counted, whether or not the report shows it.
        </InfoHint>
      </strong>
      <div data-testid="analysis-disclosure-counts" className="report-path__counts">
        <span title={`Agent without confirmation ${by.agent_without_confirmation ?? 0} · Agent confirmed by you ${by.agent_confirmed_by_user ?? 0} · you ${by.user ?? 0}`}>
          <b>{counts.inferential_tests}</b> inferential test{counts.inferential_tests === 1 ? "" : "s"}
        </span>
        {totals.filter(([, total]) => total > 0).map(([name, total]) => <span key={name}><b>{total}</b> {name}</span>)}
      </div>
      {counts.inferential_tests > 0 && (
        <div>
          Agent without confirmation {by.agent_without_confirmation ?? 0} · confirmed by you {by.agent_confirmed_by_user ?? 0} · you {by.user ?? 0}
        </div>
      )}
      {value.changes.length > 0 && (
        <details className="report-path__part">
          <summary>Changes to the data ({value.changes.length})</summary>
          <ul>
            {value.changes.map((item) => (
              <li key={`${item.at}-${item.what}`}>
                <span>{item.what}</span>
                <small>{when(item.at)} · {item.who}{item.summary && <> · {item.summary}</>}</small>
              </li>
            ))}
          </ul>
        </details>
      )}
      {specifications && (["pre_specified", "exploratory"] as const).map((key) => (
        <details key={key} className="report-path__part">
          <summary>
            <h4>{key === "pre_specified" ? "Pre-specified analyses" : "Exploratory analyses"}</h4> ({specifications[key].length})
            {key === "exploratory" && (
              <InfoHint label="About these labels">
                The labels follow the order Workbench observed on the same original data. They do not establish external preregistration or scientific validity.
              </InfoHint>
            )}
          </summary>
          <ul>
            {specifications[key].map((row, index) => (
              <li key={`${row.record_id}:${row.step_id}:${index}`}>
                <span>{row.step_id}</span>
                <small>{row.operation_id} · {row.status} · {row.verification}: {row.reason}</small>
                <details>
                  <summary>Record</summary>
                  <small>Source {row.run_id ?? "Unverified"}</small>
                  <small>Execution {row.record_id ?? "Unverified"}</small>
                  {row.specification_event_id && <small>Evidence {row.specification_event_id}</small>}
                </details>
              </li>
            ))}
          </ul>
        </details>
      ))}
      {value.entries.length > 0 && (
        <details className="report-path__part">
          <summary>Full analysis log ({value.entries.length + value.entries_omitted} entries)</summary>
          <ul data-testid="analysis-disclosure-log">
            {value.entries.map((item) => (
              <li key={`${item.at}-${item.what}`}>
                <span>{item.what}</span>
                <small>{when(item.at)} · {item.who} · {item.status}</small>
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="report-path__settings">
        <label>
          <input
            type="checkbox"
            checked={settings.include_in_exports}
            disabled={saving}
            onChange={(event) => void update({ ...settings, include_in_exports: event.target.checked })}
          />
          Include in exported reports
        </label>
        <select
          aria-label="Disclosure detail"
          value={settings.detail}
          disabled={saving}
          onChange={(event) => void update({ ...settings, detail: event.target.value as "summary" | "full" })}
        >
          <option value="summary">Summary and data changes</option>
          <option value="full">Full analysis log</option>
        </select>
        {!settings.include_in_exports && (
          <strong className="report-scope-summary__warning">Exports omit this section; the change is recorded in the log.</strong>
        )}
      </div>
    </section>
  );
}
