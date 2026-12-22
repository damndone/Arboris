import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { reportHistory, saveReport, type Report } from "../manual/manualApi";
import type { CitableFact, ReportScope } from "./factTable";
import type { ReportFigure, ReportQualitySummary } from "./reportClient";
import type { ReportCapabilityManifestEntry } from "./reportEvidence";
import type { ReportRevision } from "./reportDocument";

export function useReportScope(projectRoot: string | undefined, runId: string | null) {
  const active = useRef<symbol | null>(null);
  const scope = useMemo(() => {
    const token = Symbol();
    return { projectRoot, runId, token, isActive: () => active.current === token };
  }, [projectRoot, runId]);
  useLayoutEffect(() => {
    active.current = scope.token;
    return () => { active.current = null; };
  }, [scope]);
  return scope;
}

type WrittenList = { reports: Report[]; error?: string };
type OpenReports = { value: WrittenList; readers: Set<(value: WrittenList) => void>; revision: number };
const openReports = new Map<string, OpenReports>();

function publish(entry: OpenReports, value: WrittenList) {
  entry.value = value;
  for (const reader of entry.readers) reader(value);
}

function newVersions(saved: Report[], older: Report[]) {
  const seen = new Set(saved.map((item) => item.id));
  return [...saved, ...older.filter((item) => !seen.has(item.id))];
}

export async function saveWrittenReport(root: string, run: string, body: Parameters<typeof saveReport>[2]) {
  const saved = await saveReport(root, run, body);
  const entry = openReports.get(JSON.stringify([root, run]));
  if (entry) publish(entry, { reports: newVersions([saved.record], entry.value.reports) });
  return saved;
}

export function useWrittenReports(root: string | undefined, run: string | null) {
  const key = JSON.stringify([root, run]);
  const [state, setState] = useState<{ key: string; value: WrittenList }>();
  const refresh = useCallback(async () => {
    const entry = openReports.get(key);
    if (!entry || !root || !run) return;
    const revision = ++entry.revision;
    const prior = entry.value;
    try {
      const { reports } = await reportHistory(root, run);
      if (revision !== entry.revision) return;
      const previous = prior === entry.value ? null : new Set(prior.reports);
      const additions = previous ? entry.value.reports.filter((report) => !previous.has(report)) : [];
      publish(entry, { reports: additions.length ? newVersions(additions, reports) : reports });
    } catch (error) {
      if (revision !== entry.revision) return;
      publish(entry, { reports: entry.value.reports, error: error instanceof Error ? error.message : String(error) });
    }
  }, [key, root, run]);
  useEffect(() => {
    if (!root || !run) return;
    const entry = openReports.get(key) ?? { value: { reports: [] }, readers: new Set(), revision: 0 };
    openReports.set(key, entry);
    const update = (value: WrittenList) => setState({ key, value });
    entry.readers.add(update);
    update(entry.value);
    if (entry.readers.size === 1) void refresh();
    return () => {
      entry.readers.delete(update);
      if (!entry.readers.size) openReports.delete(key);
    };
  }, [key, refresh, root, run]);
  const value = state?.key === key ? state.value : undefined;
  return { reports: value?.reports, error: value?.error, refresh };
}

export interface ReportRecord {
  id: string;
  generatedAt: string;
  model?: string;
  instruction: string;
  text: string;
  scope: ReportScope;
  /** Context fingerprints used to detect a stale revision after lineage changes. */
  context_fingerprints?: string[];
  /** Full snapshot — includes facts the user excluded before generation. */
  facts: CitableFact[];
  /** Fact ids the user excluded; disclosed in the UI, kept for audit. */
  excluded_fact_ids: string[];
  /** Figure metadata used by [[fig:artifact_id]] markers in the report. */
  figures?: ReportFigure[];
  /** Figure ids omitted from the sent writer packet; full figures remain above. */
  excluded_figure_ids?: string[];
  /** Original generated prose, retained so an edit can reset without touching evidence. */
  generatedText?: string;
  report_standard?: "journal_full_v1";
  required_capabilities?: string[];
  capability_manifest?: ReportCapabilityManifestEntry[];
  report_quality?: ReportQualitySummary;
  /** Server-derived audit metadata; never accepted as an edit input. */
  fact_snapshot_hash?: string;
  artifact_ids?: string[];
  validation_status?: ReportQualitySummary["status"];
  /** Optional versioned prose revision; source Run/Artifact evidence stays immutable. */
  revision?: ReportRevision;
}

const MAX_RECORDS = 20;

function storageKey(projectRoot: string): string {
  return `workbench:report-history:${projectRoot}`;
}

export function loadReportHistory(projectRoot: string): ReportRecord[] {
  try {
    const raw = window.localStorage.getItem(storageKey(projectRoot));
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as ReportRecord[]) : [];
  } catch {
    return [];
  }
}

export function saveReportRecord(
  projectRoot: string,
  record: ReportRecord,
): ReportRecord[] {
  const next = [record, ...loadReportHistory(projectRoot)].slice(0, MAX_RECORDS);
  persist(projectRoot, next);
  return next;
}

export function deleteReportRecord(
  projectRoot: string,
  recordId: string,
): ReportRecord[] {
  const next = loadReportHistory(projectRoot).filter((r) => r.id !== recordId);
  persist(projectRoot, next);
  return next;
}

function persist(projectRoot: string, records: ReportRecord[]): void {
  try {
    window.localStorage.setItem(storageKey(projectRoot), JSON.stringify(records));
  } catch {
    /* quota/private-mode — history is best-effort, generation still works */
  }
}

export function makeRecordId(): string {
  return `rpt_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
}
