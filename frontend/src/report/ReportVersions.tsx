import { useEffect, useMemo, useRef, useState } from "react";
import { artifactDownloadUrl, fetchRunArtifacts } from "../api";
import { reportExportUrl, type Report } from "../manual/manualApi";
import { ReportReadingView } from "../manual/ReportEvidence";
import { agentTurnActive } from "../workbench/agent/AgentRunControls";
import { useAgentSurfaceOptional } from "../workbench/agent/AgentSurfaceContext";
import { saveWrittenReport, useReportScope, useWrittenReports, type ReportRecord } from "./reportHistory";

export type ReportVersion =
  | { key: string; kind: "written"; at: string; author: string; record: Report }
  | { key: string; kind: "generated"; at: string; author: string; record: ReportRecord }
  | { key: string; kind: "workflow"; at: string; author: string; artifactId: string };

const WORKFLOW_REPORT = /^workflow_report_.*_html$/;
const time = (at: string) => {
  const parsed = new Date(at);
  return Number.isNaN(parsed.getTime()) ? at : parsed.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
};

/** Newest first. A version's number follows the order versions were made in. */
export function useReportVersions(projectRoot: string | undefined, runId: string | null, generated: ReportRecord[]) {
  const scope = useReportScope(projectRoot, runId);
  const { reports, refresh: refreshHistory } = useWrittenReports(projectRoot, runId);
  const [catalog, setCatalog] = useState<{ scope: typeof scope; workflow: string[] }>();
  const agent = useAgentSurfaceOptional();
  const agentBusy = agent ? agentTurnActive(agent) : false;
  const wasBusy = useRef(false);
  const currentCatalog = catalog?.scope;
  useEffect(() => {
    const finished = wasBusy.current && !agentBusy;
    wasBusy.current = agentBusy;
    if (finished) void refreshHistory();
    if (!projectRoot || !runId || (currentCatalog === scope && !finished)) return;
    let cancelled = false;
    void fetchRunArtifacts(projectRoot, runId)
      .then(({ groups }) => groups.flatMap((group) => group.items).map((item) => item.artifact_id).filter((id) => WORKFLOW_REPORT.test(id)))
      .catch(() => [])
      .then((workflow) => { if (!cancelled && scope.isActive()) setCatalog({ scope, workflow }); });
    return () => { cancelled = true; };
  }, [scope, agentBusy, refreshHistory, runId, projectRoot, currentCatalog]);
  const visible = catalog?.scope === scope ? catalog : null;
  const versions = useMemo<ReportVersion[]>(() => [
    ...(visible?.workflow ?? []).map((artifactId): ReportVersion => ({ key: `workflow:${artifactId}`, kind: "workflow", at: "", author: "Workflow", artifactId })),
    ...generated.map((record): ReportVersion => ({ key: `generated:${record.id}`, kind: "generated", at: record.generatedAt, author: record.model ?? "Report writer", record })),
    ...(reports ?? []).map((record): ReportVersion => ({ key: `written:${record.id}`, kind: "written", at: record.created_at, author: record.author === "agent" ? "Agent" : "You", record })),
  ].sort((a, b) => a.at.localeCompare(b.at)).reverse(), [generated, visible, reports]);
  return { versions };
}

export function versionLabel(version: ReportVersion, number: number): string {
  return [`Version ${number}`, version.author, version.at && time(version.at)].filter(Boolean).join(" · ");
}

export function ReportVersionPicker({ versions, selected, onSelect }: { versions: ReportVersion[]; selected: string; onSelect: (key: string) => void }) {
  return (
    <select className="report-versions" aria-label="Report version" value={selected} onChange={(event) => onSelect(event.target.value)}>
      {versions.map((version, index) => (
        <option key={version.key} value={version.key}>{versionLabel(version, versions.length - index)}</option>
      ))}
    </select>
  );
}

/** A saved version that is not the report writer's: read as it was saved. */
export function SavedVersionBody({ version, projectRoot, runId }: { version: Exclude<ReportVersion, { kind: "generated" }>; projectRoot: string; runId: string }) {
  const [page, setPage] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const url = version.kind === "workflow" ? artifactDownloadUrl(projectRoot, runId, version.artifactId) : null;
  useEffect(() => {
    if (!url) return undefined;
    const request = new AbortController();
    setPage(null);
    setFailed(false);
    fetch(url, { signal: request.signal })
      .then((response) => (response.ok ? response.text() : Promise.reject(new Error(String(response.status)))))
      .then((text) => { if (!request.signal.aborted) setPage(text); })
      .catch(() => { if (!request.signal.aborted) setFailed(true); });
    return () => request.abort();
  }, [url]);
  if (version.kind === "written") {
    return (
      <div data-testid="report-body" className="report-review-panel__body">
        <h3>{version.record.title}</h3>
        <a href={reportExportUrl(projectRoot, runId, version.record.id, "html")} download>
          Download report HTML
        </a>
        <ReportReadingView text={version.record.text} facts={version.record.facts} />
      </div>
    );
  }
  if (failed) return <p className="report-review-panel__note" role="alert">This report could not be loaded.</p>;
  return page === null
    ? <p className="report-review-panel__note">Loading…</p>
    : <iframe className="report-review-panel__page" srcDoc={page} sandbox="" title="Workflow report" />;
}

/** The newest saved prose becomes a new version with the same words and evidence. */
export async function restoreWritten(projectRoot: string, runId: string, version: Report, newest: Report | null): Promise<void> {
  await saveWrittenReport(projectRoot, runId, {
    id: `mrpt_${crypto.randomUUID()}`,
    source_fingerprint: version.source_fingerprint,
    title: version.title,
    text: version.text,
    fact_ids: version.facts.map((fact) => fact.id),
    figure_ids: version.figures.map((figure) => figure.artifact_id),
    parent_report_id: newest && newest.document_id === version.document_id ? newest.id : null,
  });
}
