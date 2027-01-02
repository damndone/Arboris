import { RunVersionPicker } from "../workbench/RunVersionPicker";
import { resolveTableRunScope } from "../workbench/views/tableRunScope";
import { useAgentEnabled } from "../workbench/featureFlags";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { useForest } from "../workbench/ForestContext";
import { useWorkbenchOptional } from "../workbench/WorkbenchStateProvider";
import {
  displayEvidenceLabel,
  groupFactIds,
  groupFacts,
} from "./reportEvidence";
import {
  REPORT_PROMPT_PLACEHOLDER,
} from "./reportClient";
import { ReportFigureSelection } from "./ReportFigureSelection";
import { AnalysisDisclosure } from "./AnalysisDisclosure";
import { ReportComposer } from "./ReportComposer";
import { PredictionResearchReportSections } from "./PredictionResearchReportSections";
import {
  buildRegressionTablePacket,
  RegressionTable,
} from "./RegressionTable";
import {
  FamilyEvidence,
  type FamilyModelResult,
} from "./FamilyEvidence";
import {
  ReportWorkspaceProvider,
  useReportWorkspaceOptional,
  useReportWorkspace,
} from "./ReportWorkspaceContext";
import type { CitableFact } from "./factTable";
import type { ReportRecord } from "./reportHistory";
import { agentTurnActive } from "../workbench/agent/AgentRunControls";
import { useAgentSurfaceOptional } from "../workbench/agent/AgentSurfaceContext";
import { formatEstimate } from "../format/numbers";
import "./report.css";
import { EvidenceToggle, ReportSources } from "./ReportSources";
import { ManualReportPanel } from "../manual/ManualReportPanel";
import { InfoHint } from "../theme/InfoHint";
import { MethodNotices } from "../runResult/EngineProvenanceNotice";
import { ResultSection } from "../workbench/views/ResultSection";
import { ChevronDownIcon } from "../workspace/icons";
import { Segmented } from "../theme/Segmented";

export function ReportView({ projectRoot, focusRequest = 0 }: { projectRoot?: string; focusRequest?: number }) {
  const wb = useWorkbenchOptional();
  const setAgentFocus = wb?.dispatch.setAgentFocus;
  const forest = useForest();
  const focusRun = forest?.activeRunId;
  useEffect(() => {
    if (!setAgentFocus || !focusRun) return;
    setAgentFocus({ kind: "report", id: focusRun, runId: focusRun });
    return () => setAgentFocus(null);
  }, [focusRun, setAgentFocus]);
  const agentEnabled = useAgentEnabled();
  const [preferredWriter, setWriter] = useState<"manual" | "ai">("manual");
  const writer = agentEnabled ? preferredWriter : "manual";
  const manualFocus = useRef<number>();
  useEffect(() => {
    if (agentEnabled && focusRequest > 0 && manualFocus.current !== focusRequest) setWriter("ai");
  }, [agentEnabled, focusRequest]);
  const writers = (
    <div className="report-writer">
      {wb && !wb.state.tabs?.some((tab) => tab.kind === "report-review") && (
        <button type="button" className="report-writer__review" onClick={wb.dispatch.openReportReview}>Review</button>
      )}
      <Segmented role="group" aria-label="Report writing mode">
        <button type="button" aria-pressed={writer === "manual"} title="Write from the computed evidence; no language model" onClick={() => { manualFocus.current = focusRequest; setWriter("manual"); }}>
          Write by hand
        </button>
        {agentEnabled && <button type="button" aria-pressed={writer === "ai"} title="Write a journal report from selected evidence with the configured model" onClick={() => setWriter("ai")}>
          With AI
        </button>}
      </Segmented>
    </div>
  );
  return (
    <>
      {forest && focusRun && forest.forest?.heads?.length > 0 ? (
        <RunVersionPicker
          forest={forest.forest}
          runIds={resolveTableRunScope({ forest: forest.forest, activeRunId: focusRun, selectedKey: null, fallbackRunId: focusRun })}
          activeRunId={focusRun}
          label="Report run"
          subject="report"
          testId="report-view-run-picker"
          onPick={forest.setActiveRunId}
        >
          {writers}
        </RunVersionPicker>
      ) : writers}
      {writer === "ai" && <AIReportView projectRoot={projectRoot} focusRequest={focusRequest} />}
      <div hidden={writer !== "manual"} className="report-manual">
        {projectRoot && focusRun ? (
          <ManualReportPanel key={`${projectRoot}:${focusRun}`} projectRoot={projectRoot} runId={focusRun} />
        ) : (
          <p className="report-page__empty">Select a completed run to write a report.</p>
        )}
      </div>
    </>
  );
}

function AIReportView({ projectRoot, focusRequest = 0 }: { projectRoot?: string; focusRequest?: number }) {
  const workspace = useReportWorkspaceOptional();
  if (workspace) return <ReportViewContent focusRequest={focusRequest} />;
  return (
    <ReportWorkspaceProvider projectRoot={projectRoot}>
      <ReportViewContent focusRequest={focusRequest} />
    </ReportWorkspaceProvider>
  );
}

const FACTS_ID = "report-facts";
const FIGURES_ID = "report-figures";

function counted(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function showSection(id: string) {
  document.getElementById(id)?.scrollIntoView({ block: "start", behavior: "smooth" });
}

/** A draft that ran out of time says what to do next; other problems keep their own words. */
function readableProblem(problem: string): string {
  return /^LLM_REPORT_(DEADLINE_EXCEEDED|CLIENT_TIMEOUT)\b/.test(problem)
    ? "The model did not finish the report in time. Send less evidence or choose a faster model, then try again."
    : problem;
}

/** Center-column report writing surface. Review prose is rendered by ReportReviewPanel. */
export function ReportViewContent({ focusRequest = 0 }: { focusRequest?: number } = {}) {
  const evidencePanelId = useId();
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const agent = useAgentSurfaceOptional();
  const forest = useForest();
  const wb = useWorkbenchOptional();
  const workspace = useReportWorkspace();
  const table = workspace.table;
  const activeRunId = workspace.activeRunId;
  const excludedIds = new Set(workspace.excludedFactIds);
  const excludedFigureIds = new Set(workspace.excludedFigureIds);

  if (!forest || !forest.activeRunId || !table) {
    return (
      <div className="report-page__empty">Select a completed run to write a report.</div>
    );
  }

  const jumpToNode = (nodeKey: string) => {
    if (!wb) return;
    wb.dispatch.setView("graph");
    wb.dispatch.selectByCanvasClick(nodeKey);
  };
  const regressionTable = buildRegressionTablePacket(workspace.modelResults);
  const resultFamilies = [...new Set(
    workspace.modelResults.map((result) => result.model_type?.trim() || "unknown model"),
  )];
  const hasCurrentReport = workspace.current !== null;
  const promptValue = hasCurrentReport ? workspace.revisionInstruction : workspace.instruction;
  const promptChange = hasCurrentReport
    ? workspace.onRevisionInstructionChange
    : workspace.onInstructionChange;
  const promptSubmit = hasCurrentReport
    ? () => void workspace.reviseReport()
    : () => void workspace.generateReport();

  const sentFacts = hasCurrentReport ? workspace.currentIncludedFacts : workspace.includedFacts;
  const sentFigures = hasCurrentReport ? workspace.currentIncludedFigures : workspace.includedFigures;
  const problems = [workspace.error, workspace.figureInventoryError].filter((problem) => problem !== null);
  const current = workspace.current;
  const violations = current?.report_quality?.violations?.map((item) => typeof item === "string" ? item : item.message).join("; ");

  return (
    <div data-testid="report-view" className="report-page">
      <style>{`@media print {
        body * { visibility: hidden !important; }
        [data-testid="report-body"], [data-testid="report-body"] * { visibility: visible !important; }
        [data-testid="report-body"] { position: absolute !important; left: 0 !important; top: 0 !important; max-width: none !important; width: 100% !important; }
      }`}</style>
      <div className="report-document-layout">
        <div className="report-document report-cards">
          <div>
            <ReportComposer
              value={promptValue}
              onChange={promptChange}
              onSubmit={promptSubmit}
              submitLabel={hasCurrentReport ? "Revise draft" : "Generate report"}
              placeholder={REPORT_PROMPT_PLACEHOLDER}
              ariaLabel={hasCurrentReport ? "Report revision instruction" : "Report instruction"}
              contextParts={hasCurrentReport ? workspace.currentContextParts : workspace.reportContextParts}
              evidence={[
                { label: counted(sentFacts.length, "fact"), onOpen: () => showSection(FACTS_ID) },
                ...(sentFigures.length > 0
                  ? [{ label: counted(sentFigures.length, "figure"), onOpen: () => showSection(FIGURES_ID) }]
                  : []),
              ]}
              focusRequest={focusRequest}
              allowEmptySubmit={!hasCurrentReport}
              busy={workspace.generating}
              onStop={workspace.stopGenerating}
              disabled={
                workspace.figureContextLoading
                || workspace.figureInventoryError !== null
                || sentFacts.length === 0
              }
              submitDisabled={workspace.postEstimationLoadError !== null || Boolean(agent && !workspace.projectRoot)}
            />
            <ReportActionBar>
              <EvidenceToggle open={evidenceOpen} controls={evidencePanelId} onToggle={() => setEvidenceOpen(!evidenceOpen)} />
              {agent && (
                <button type="button"
                  title="Hand the instruction to the Agent conversation, which uses its own tools and context"
                  disabled={!promptValue.trim() || agentTurnActive(agent) || workspace.generating || Boolean(agent.durableTurns?.length)}
                  onClick={() => void agent.sendPrompt(promptValue.trim())}>
                  Send instruction to Agent
                </button>
              )}
              <InfoHint label="About writing with AI">
                {current
                  ? `Revises the draft saved ${new Date(current.generatedAt).toLocaleString()} with its saved evidence.`
                  : "Writes a journal report from the evidence selected below."}
                {" "}That evidence goes to the configured model under this project’s data-sharing policy.
              </InfoHint>
            </ReportActionBar>
          </div>

          {problems.map((problem) => <div key={problem} role="alert" className="report-problem" title={problem}>{readableProblem(problem)}</div>)}
          {workspace.postEstimationLoadError && (
            <div data-testid="report-post-estimation-load-error" role="alert" className="report-problem">{workspace.postEstimationLoadError}</div>
          )}
          {current && workspace.currentQualityStatus && workspace.currentQualityStatus !== "exportable" && (
            <div data-testid="report-quality-issues" className="report-problem">
              This revision needs attention before formal export: {violations || workspace.currentQualityStatus}.
            </div>
          )}

          <ResultSection
            id={FACTS_ID}
            testId="report-evidence-divider"
            title="Evidence to send"
            hint="Only the selected rows go to the writer. Their values are read-only, and what you leave out is recorded with the report."
            actions={<span className="report-cards__count">{workspace.includedFacts.length} of {workspace.allFacts.length}</span>}
          >
            <FactTablePreview facts={workspace.allFacts} sentIds={new Set(workspace.includedFacts.map((fact) => fact.id))} excludedIds={excludedIds} onToggle={workspace.toggleFact} onJump={jumpToNode} />
          </ResultSection>
          <ReportFigureSelection
            figures={workspace.reportFigures}
            excludedFigureIds={excludedFigureIds}
            onToggle={workspace.toggleFigure}
            onUseRecommended={workspace.useRecommendedFigures}
            onIncludeAll={workspace.includeAllFigures}
          />
          {workspace.figureContextLoading && !current && <div className="report-cards__count" role="status">Loading figure data…</div>}
          <ResultSection testId="report-scope-divider" title="Source results" collapsed hint="What this run computed. It is here to check against and is not sent on its own.">
            <PredictionResearchReportSections evidence={workspace.predictionEvidence} />
            <div className="wb-result-table-scroll"><RegressionTable packet={regressionTable} /></div>
            <MethodNotices models={workspace.modelResults} />
            <div className="rs-part__body">
              <FamilyEvidence
                modelResults={workspace.modelResults as unknown as FamilyModelResult[]}
                artifacts={workspace.familyEvidenceArtifacts}
              />
            </div>
          </ResultSection>
          <HistoryList
            history={workspace.history}
            currentId={current?.id ?? null}
            onOpen={workspace.openReport}
            onDelete={workspace.deleteReport}
          />
        </div>
        <ReportSources open={evidenceOpen} id={evidencePanelId}>
          <section data-testid="report-scope-summary" className="report-scope-summary">
            <strong>Scope</strong>
            <dl data-testid="report-provenance" className="report-scope-summary__facts">
              <div><dt>Run</dt><dd><code>{table.scope.run_id}</code></dd></div>
              <div><dt>Steps</dt><dd>{table.scope.node_count}</dd></div>
              <div>
                <dt>Facts sent</dt>
                <dd>
                  {workspace.includedFacts.length} of {workspace.allFacts.length}
                  {excludedIds.size > 0 && <strong className="report-scope-summary__warning"> ({excludedIds.size} excluded by user, recorded)</strong>}
                </dd>
              </div>
              <div>
                <dt>Figures sent</dt>
                <dd>
                  {workspace.includedFigures.length} of {workspace.reportFigures.length}
                  {excludedFigureIds.size > 0 && <strong className="report-scope-summary__warning"> ({excludedFigureIds.size} left out)</strong>}
                </dd>
              </div>
              {current?.model && (
                <div>
                  <dt>Written by</dt>
                  <dd>
                    {current.model} · {new Date(current.generatedAt).toLocaleString()}
                    {current.excluded_fact_ids.length > 0 && (
                      <strong className="report-scope-summary__warning"> · {current.excluded_fact_ids.length} facts were excluded when this report was generated</strong>
                    )}
                  </dd>
                </div>
              )}
              {current && (current.report_standard || workspace.currentQualityStatus) && (
                <div data-testid="report-quality-status">
                  <dt>Quality</dt>
                  <dd>{workspace.currentQualityStatus ?? "unknown"} · {current.report_standard ?? "legacy"}</dd>
                </div>
              )}
            </dl>
            {workspace.currentIsStale && (
              <strong data-testid="report-stale" className="report-scope-summary__warning">Source evidence changed; this revision is stale.</strong>
            )}
          </section>
          <AnalysisDisclosure projectRoot={workspace.projectRoot} runId={activeRunId} />
        </ReportSources>
      </div>
      <span aria-hidden="true" data-report-result-families={resultFamilies.join(",")} hidden />
    </div>
  );
}

function ReportActionBar({ children }: { children?: ReactNode }) {
  const workspace = useReportWorkspace();
  const [moreFormatsOpen, setMoreFormatsOpen] = useState(false);
  const moreFormatsRef = useRef<HTMLDivElement>(null);
  const hasReport = workspace.current !== null;

  useEffect(() => {
    if (!moreFormatsOpen) return undefined;
    const closeOnOutsidePress = (event: MouseEvent) => {
      const target = event.target;
      if (target instanceof Node && moreFormatsRef.current?.contains(target)) return;
      setMoreFormatsOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMoreFormatsOpen(false);
    };
    document.addEventListener("mousedown", closeOnOutsidePress);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("mousedown", closeOnOutsidePress);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [moreFormatsOpen]);

  const exportFormat = (format: "html" | "docx" | "tex") => {
    setMoreFormatsOpen(false);
    void workspace.exportReport(format);
  };

  return (
    <div className="report-action-bar" data-testid="report-action-bar">
      {children}
      <span className="report-action-bar__space" />
      <button type="button" aria-label="New report" onClick={workspace.startNewReport}>
        New
      </button>
      <button
        type="button"
        aria-label="Edit report"
        onClick={workspace.beginEditing}
        disabled={!hasReport || workspace.editing}
      >
        Edit
      </button>
      <button
        type="button"
        aria-label="Export report"
        title="Download the current report"
        onClick={() => void workspace.exportReport("pdf-print")}
        disabled={workspace.exporting || !workspace.projectRoot || !workspace.reportExportAllowed || !hasReport}
      >
        Export
      </button>
      <button
        type="button"
        aria-label="Export result table"
        title="Download the authoritative result table as XLSX"
        onClick={() => void workspace.exportResultTable()}
        disabled={workspace.resultTableExporting || !workspace.projectRoot || !hasReport}
      >
        Result table
      </button>
      <div className="report-action-bar__more" ref={moreFormatsRef}>
        <button
          type="button"
          aria-label="More formats"
          aria-expanded={moreFormatsOpen}
          onClick={() => setMoreFormatsOpen((open) => !open)}
        >
          More formats <ChevronDownIcon />
        </button>
        {moreFormatsOpen && (
          <div className="report-action-bar__menu" role="menu" aria-label="More report formats">
            <button type="button" role="menuitem" onClick={() => exportFormat("html")} disabled={!hasReport || !workspace.reportExportAllowed}>
              HTML
            </button>
            <button type="button" role="menuitem" onClick={() => exportFormat("docx")} disabled={!hasReport || !workspace.reportExportAllowed}>
              Word
            </button>
            <button type="button" role="menuitem" onClick={() => exportFormat("tex")} disabled={!hasReport || !workspace.reportExportAllowed}>
              LaTeX (.zip)
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function FactTablePreview({
  facts,
  sentIds,
  excludedIds,
  onToggle,
  onJump,
}: {
  facts: CitableFact[];
  /** Facts the writer gets: a ticked figure fact is still left out while its figure is. */
  sentIds: ReadonlySet<string>;
  excludedIds: ReadonlySet<string>;
  onToggle: (factId: string) => void;
  onJump: (nodeKey: string) => void;
}) {
  if (facts.length === 0) {
    return <div className="rs-empty">No citable facts on this run's lineage yet.</div>;
  }
  return (
    <div data-testid="report-fact-preview" className="report-facts">
      {groupFacts(facts).map((group) => {
        const ids = groupFactIds(group);
        const includedCount = ids.filter((id) => sentIds.has(id)).length;
        const setGroupIncluded = (included: boolean) => {
          ids.forEach((id) => {
            const currentlyIncluded = !excludedIds.has(id);
            if (currentlyIncluded !== included) onToggle(id);
          });
        };
        return (
          <details key={group.id} className="report-facts__group">
            <summary>
              <span>{group.label}</span> <small>{includedCount} of {group.facts.length}</small>
            </summary>
            <div className="report-facts__actions">
              <button type="button" onClick={() => setGroupIncluded(true)}>Include all</button>
              <button type="button" onClick={() => setGroupIncluded(false)}>Exclude all</button>
            </div>
            <div className="report-facts__scroll">
              <table className="rs-table">
                <tbody>
                  {group.facts.map((fact) => {
                    const excluded = excludedIds.has(fact.id);
                    return (
                      <tr key={fact.id} data-excluded={!sentIds.has(fact.id) || undefined}>
                        <th scope="row">
                          <label>
                            <input type="checkbox" aria-label={`Include fact ${fact.id}`} checked={!excluded} onChange={() => onToggle(fact.id)} />
                            {displayEvidenceLabel(fact)}
                          </label>
                        </th>
                        <td title={String(fact.value)}>{typeof fact.value === "number" ? formatEstimate(fact.value) : String(fact.value)}</td>
                        <td className="rs-text">
                          <button type="button" className="report-facts__source" onClick={() => onJump(fact.node_key)}>{fact.node_label}</button>
                        </td>
                        <td className="rs-text">
                          <details>
                            <summary aria-label={`Evidence details for fact ${fact.id}`}>Details</summary>
                            <div>id: {fact.id}</div>
                            <div>field: {fact.field}</div>
                            <div>step: {fact.node_key}</div>
                          </details>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </details>
        );
      })}
    </div>
  );
}

function HistoryList({
  history,
  currentId,
  onOpen,
  onDelete,
}: {
  history: ReportRecord[];
  currentId: string | null;
  onOpen: (record: ReportRecord) => void;
  onDelete: (record: ReportRecord) => void;
}) {
  if (history.length === 0) return null;
  return (
    <ResultSection testId="report-history" title="Report history" count={history.length}>
      <ul className="report-history">
        {history.map((record) => (
          <li key={record.id} aria-current={record.id === currentId || undefined}>
            <button type="button" className="report-history__open" onClick={() => onOpen(record)} title={record.generatedAt}>
              {new Date(record.generatedAt).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
            </button>
            <span>
              {record.model ?? "?"} · {record.facts.length - record.excluded_fact_ids.length}/{record.facts.length} facts
              {record.figures && <> · {record.figures.length - (record.excluded_figure_ids?.length ?? 0)}/{record.figures.length} figures</>}
              {(record.excluded_fact_ids.length > 0 || (record.excluded_figure_ids?.length ?? 0) > 0) && " (curated)"}
            </span>
            <span className="report-history__instruction" title={record.instruction}>{record.instruction}</span>
            <button type="button" className="report-history__delete" onClick={() => onDelete(record)} aria-label={`Delete report ${record.id}`}>✕</button>
          </li>
        ))}
      </ul>
    </ResultSection>
  );
}
