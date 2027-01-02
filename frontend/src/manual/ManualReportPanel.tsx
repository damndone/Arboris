// v1.9.0 — writing a report by hand, without a language model. A draft starts
// from the run's computed evidence; the prose is the person's, the numbers
// stay read-only and cited. Every save is a new version linked to the one it
// revises, and exports carry that saved version with its evidence.

import { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { ReportSourceEditor } from "../report/ReportSourceEditor";
import { AnalysisDisclosure } from "../report/AnalysisDisclosure";
import { EvidenceToggle, ReportSources } from "../report/ReportSources";
import { reportDraft, reportExportUrl, type Draft, type Report } from "./manualApi";
import { saveWrittenReport, useWrittenReports } from "../report/reportHistory";
import { ReportReadingView, factLabel, factValue, markersIn } from "./ReportEvidence";
import { MethodNotices } from "../runResult/EngineProvenanceNotice";
import { InfoHint } from "../theme/InfoHint";
import "./manual.css";
import { Segmented } from "../theme/Segmented";

const EXPORTS: Array<{ format: string; label: string }> = [
  { format: "html", label: "Export HTML" },
  { format: "docx", label: "Export DOCX" },
  { format: "tex", label: "Export TEX" },
  { format: "pdf-print", label: "Export print-ready HTML" },
];

const newSaveId = () => `mrpt_${crypto.randomUUID()}`;
const message = (reason: unknown) => (reason instanceof Error ? reason.message : String(reason));

export function ManualReportPanel({ projectRoot, runId }: { projectRoot: string; runId: string }) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const { reports: history = [], error: historyError } = useWrittenReports(projectRoot, runId);
  const [current, setCurrent] = useState<Report | null>(null);
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [facts, setFacts] = useState<string[]>([]);
  const [figures, setFigures] = useState<string[]>([]);
  const [reading, setReading] = useState(true);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // One id per unsaved edit: a retried save is the same save.
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  // A run can carry thousands of facts: the list renders only while open.
  const [factsOpen, setFactsOpen] = useState(false);
  const evidenceId = useId();
  const saveId = useRef(newSaveId());
  const pending = useRef(false);

  const edited = useCallback(() => {
    setSaved(false);
    saveId.current = newSaveId();
  }, []);
  const startFrom = (next: Draft) => {
    setDraft(next);
    setCurrent(null);
    setTitle(next.title);
    setText(next.text);
    setFacts(next.facts.map((fact) => fact.id));
    setFigures(next.figures.map((figure) => figure.artifact_id));
    edited();
  };
  const open = (report: Report) => {
    setCurrent(report);
    setTitle(report.title);
    setText(report.text);
    setFacts(report.facts.map((fact) => fact.id));
    setFigures(report.figures.map((figure) => figure.artifact_id));
    setSaved(true);
    saveId.current = newSaveId();
  };

  useEffect(() => {
    let live = true;
    setBusy(true);
    setError("");
    reportDraft(projectRoot, runId)
      .then((first) => { if (live) startFrom(first); })
      .catch((reason) => live && setError(message(reason)))
      .finally(() => live && setBusy(false));
    return () => {
      live = false;
    };
    // Deliberately partial dependency list.
  }, [projectRoot, runId]);

  async function newDraft() {
    setBusy(true);
    setError("");
    try {
      startFrom(await reportDraft(projectRoot, runId));
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!draft || pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await saveWrittenReport(projectRoot, runId, {
        id: saveId.current,
        title,
        text,
        source_fingerprint: current?.source_fingerprint ?? draft.source_fingerprint,
        fact_ids: facts,
        figure_ids: figures,
        ...(current ? { parent_report_id: current.id } : {}),
      });
      open(result.record);
    } catch (reason) {
      setError(message(reason));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  const evidence = current?.facts ?? draft?.facts ?? [];
  const figureEvidence = current?.figures ?? draft?.figures ?? [];
  const limitations = current?.limitations ?? draft?.limitations ?? [];
  const choose = (list: string[], id: string, on: boolean) => (on ? [...list, id] : list.filter((value) => value !== id));
  const selectedFacts = useMemo(() => new Set(facts), [facts]);
  const toggleFact = useCallback((id: string, on: boolean) => {
    edited();
    setFacts((old) => choose(old, id, on));
  }, [edited]);

  const markers = markersIn(text, evidence);
  return (
    <section className="manual-panel mr" aria-label="Manual report">
      {error && <p role="alert">{error}</p>}
      {historyError && <p role="alert">Report history unavailable: {historyError}</p>}
      <div className="report-document-layout">
        <fieldset className="report-document mr-doc" disabled={busy || !draft}>
          <legend className="ws-visually-hidden">Report</legend>
          <input
            className="mr-title"
            aria-label="Report title"
            maxLength={300}
            value={title}
            placeholder="Report title"
            onChange={(event) => {
              edited();
              setTitle(event.target.value);
            }}
          />
          <div className="mr-toolbar">
            <Segmented role="group" aria-label="Report display">
              <button type="button" aria-pressed={reading} onClick={() => setReading(true)} title="How the report reads, with values filled in">Preview</button>
              <button type="button" aria-pressed={!reading} onClick={() => setReading(false)} title="Write and change the text">Edit text</button>
            </Segmented>
            {!reading && (
              <InfoHint label="About numbers in the text">
                Numbers are kept as markers like [[v:f_…]] ({markers.length} here) and filled from the evidence when the report is shown or exported, so they stay exact. Delete a marker to drop its number.
              </InfoHint>
            )}
            <span className="mr-status" role="status">
              {busy ? "Working…" : saved && current ? `Saved · revision ${current.revision_number}` : current ? `Editing revision ${current.revision_number}` : "Not saved yet"}
            </span>
            <span className="mr-spacer" />
            <EvidenceToggle className="mr-button mr-evidence" open={evidenceOpen} controls={evidenceId} onToggle={() => setEvidenceOpen(!evidenceOpen)} />
            <button type="button" className="mr-button" disabled={busy} onClick={() => void newDraft()} title="Start again from the run's current evidence">
              New draft
            </button>
            <button type="button" className="mr-button mr-button--primary" disabled={!title.trim() || !text.trim() || saved} onClick={() => void save()}>
              {current ? "Save report revision" : "Save manual report"}
            </button>
          </div>
          <MethodNotices models={draft?.method_notices ?? []} />

          {reading ? (
            <article className="mr-paper">
              <ReportReadingView text={text} facts={evidence} />
            </article>
          ) : (
            <div className="mr-editor">
              <label className="manual-field">
                <span className="ws-visually-hidden">Report text</span>
                <textarea
                  aria-label="Report text"
                  maxLength={2_000_000}
                  value={text}
                  onChange={(event) => {
                    edited();
                    setText(event.target.value);
                  }}
                />
              </label>
              {markers.length > 0 && (
                <details className="mr-legend">
                  <summary>What each marker shows ({markers.length})</summary>
                  <dl>
                    {markers.map(({ marker, fact }) => (
                      <div key={marker} data-missing={!fact || undefined}>
                        <dt><code>{marker}</code></dt>
                        <dd>{fact ? `${factLabel(fact)}: ${factValue(fact)}` : "Names no single selected fact; it will be refused on save."}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
            </div>
          )}

          {limitations.length > 0 && (
            <details className="mr-limits">
              <summary>Limits of this evidence ({limitations.length})</summary>
              <ul>{limitations.map((line, index) => <li key={index}>{line}</li>)}</ul>
            </details>
          )}

          {saved && current && (
            <section aria-label="Saved manual report" className="mr-saved">
              <ReportSourceEditor key={current.id} root={projectRoot} run={runId} kind="manual" id={current.id} />
              <span>Download revision {current.revision_number}:</span>
              {EXPORTS.map(({ format, label }) => (
                <a key={format} className="mr-button" href={reportExportUrl(projectRoot, runId, current.id, format)} download>{label}</a>
              ))}
            </section>
          )}
        </fieldset>

        <ReportSources open={evidenceOpen} id={evidenceId}>
          <fieldset disabled={busy || !draft}>
            {current && <p className="report-cards__count">Saved evidence is fixed; a new draft can use other evidence.</p>}
            <details className="report-path__part" onToggle={(event) => setFactsOpen(event.currentTarget.open)}>
              <summary>Computed evidence ({facts.length} selected)</summary>
              {factsOpen && <FactChecklist evidence={evidence} selected={selectedFacts} locked={current !== null} onToggle={toggleFact} />}
            </details>
            <details className="report-path__part">
              <summary>Figures ({figures.length} selected)</summary>
              {figureEvidence.map((figure) => (
                <label key={figure.artifact_id}>
                  <input
                    type="checkbox"
                    disabled={current !== null}
                    checked={figures.includes(figure.artifact_id)}
                    onChange={(event) => {
                      edited();
                      setFigures((old) => choose(old, figure.artifact_id, event.target.checked));
                    }}
                  />
                  <span title={figure.chart_type}>{figure.artifact_id.replace(/_/g, " ")}</span>
                </label>
              ))}
            </details>
            {history.length > 0 && (
              <details className="report-path__part">
                <summary>Saved versions ({history.length})</summary>
                {history.map((report) => (
                  <button type="button" key={report.id} className="report-saved-version" aria-current={report.id === current?.id || undefined} disabled={busy} title={report.created_at} onClick={() => open(report)}>
                    <span>{report.title} · version {report.revision_number}</span>
                    <small>{new Date(report.created_at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</small>
                  </button>
                ))}
              </details>
            )}
            <AnalysisDisclosure projectRoot={projectRoot} runId={runId} />
          </fieldset>
        </ReportSources>
      </div>
    </section>
  );
}

type Fact = Draft["facts"][number];

/** The selectable evidence. Memoised so typing in the report does not
 * re-render one checkbox per computed value. */
const FactChecklist = memo(function FactChecklist({
  evidence,
  selected,
  locked,
  onToggle,
}: {
  evidence: Fact[];
  selected: ReadonlySet<string>;
  locked: boolean;
  onToggle: (id: string, on: boolean) => void;
}) {
  return (
    <div className="manual-facts">
      {evidence.map((fact) => (
        <label key={fact.id}>
          <input
            type="checkbox"
            disabled={locked}
            checked={selected.has(fact.id)}
            onChange={(event) => onToggle(fact.id, event.target.checked)}
          />
          <span title={`${fact.field}\nExact value: ${String(fact.value)}\nRun ${fact.source.run_id}`}>{factLabel(fact)}: {factValue(fact)}</span>
          </label>
      ))}
    </div>
  );
});
