// v1.9.0 — what a preview promises and what a run produced. A preview lists
// its effects and risks and waits for Confirm; a finished run lists each step
// with its result, opened in place or in the workspace.

import { useLayoutEffect, useRef, useState } from "react";
import { artifactUrl, htmlPolicy, readArtifact, type Operation, type Outcome } from "../manualApi";
import { CALCULATION_LABEL, CalculationNote, explained } from "../../workspace/result/CalculationNote";
import { CrossRunTable } from "../../workspace/result/CrossRunTable";
import { ResultValue } from "./ResultValue";

const STATUS: Record<string, string> = {
  awaiting_confirmation: "Ready to run",
  completed: "Completed",
  partial: "Partly completed",
  failed: "Failed",
  running: "Running",
};

export const statusLabel = (status: string) => STATUS[status] ?? status.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

function errorText(error: Outcome["error"]): string | null {
  if (!error) return null;
  const message = error.message ?? error.detail ?? error.code;
  return typeof message === "string" ? message : JSON.stringify(error);
}

type Step = Outcome["steps"][number];
type Shown = { key: string; pending?: boolean; value?: unknown; html?: string; download?: string; error?: string };
const downloadLabel = { html: "HTML", pdf: "PDF", xlsx: "Excel" };

function ReportPreview({ html }: { html: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState<number>();
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;
    const update = () => setWidth(element.clientWidth);
    update();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const bounds = width ? `<style>html { max-width: ${width}px } h1, p, li { overflow-wrap: anywhere }
    #statistical-exploration td { white-space: nowrap }</style>` : "";
  return <div ref={box} className="op-outcome__report">
    {width !== undefined && <iframe key={width} title="Analysis report" sandbox="" referrerPolicy="no-referrer"
      srcDoc={"<!doctype html>" + htmlPolicy + bounds + html.replace(/^\s*<!doctype html>/i, "")} />}
  </div>;
}

export function OutcomeView({
  projectRoot,
  outcome,
  operations,
  busy,
  onConfirm,
  onOpenRun,
  onRetry,
  onUseMethod,
}: {
  projectRoot: string;
  outcome: Outcome;
  operations: Operation[];
  busy: boolean;
  onConfirm: () => void;
  onOpenRun: (runId: string, nodeId: string) => void;
  onRetry?: () => void;
  onUseMethod?: (stepId: string, operationId: string) => void;
}) {
  const [shown, setShown] = useState<Shown | null>(null);
  const request = useRef(0);
  const heading = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => {
    const title = heading.current;
    const panel = title?.closest(".op-editor");
    if (!panel || (document.activeElement !== document.body && !panel.contains(document.activeElement))) return;
    title?.focus({ preventScroll: true });
    title?.parentElement?.scrollIntoView?.({ block: "nearest" });
  }, [outcome]);
  const name = (id: string) => operations.find((op) => op.id === id)?.name ?? id.replace(/[._]/g, " ");
  const error = outcome.steps.some((step) => step.error) ? null : errorText(outcome.error);
  const show = async (run: string, id: string, report: boolean) => {
    const key = `${run}:${id}`;
    const current = ++request.current;
    if (shown?.key === key) return setShown(null);
    setShown({ key, pending: true });
    try {
      const response = await readArtifact(projectRoot, run, id);
      const type = response.headers.get("content-type")?.split(";")[0].toLowerCase();
      let result: Shown;
      if (report) {
        if (type !== "text/html") throw new Error("The saved report is not HTML.");
        result = { key, html: await response.text() };
      } else {
        result = type?.includes("json") ? { key, value: await response.json() } : { key, download: artifactUrl(projectRoot, run, id) };
      }
      if (request.current === current) setShown(result);
    } catch (reason) {
      if (request.current === current) setShown({ key, error: reason instanceof Error ? reason.message : String(reason) });
    }
  };

  const fitRuns = Array.from(new Set(outcome.steps.flatMap(step => step.status === "completed"
    ? step.node_refs.filter(node => node.model).map(node => node.run_id) : [])));
  const research = outcome.research;
  const risks = research ? outcome.risks.filter((risk) => !research.assumptions.includes(risk)) : outcome.risks;
  const evidence = new Set(research?.results?.flatMap((result) => result.refs));
  const actions = (step: Step) => {
    const models = step.node_refs.filter((node) => node.model);
    const nodes = step.node_refs.map(({ run_id, node_id, model }) => (
      <button key={`${run_id}:${node_id}`} type="button" className="op-link" title={run_id} onClick={() => onOpenRun(run_id, node_id)}>
        {model ? (models.length === 1 ? "Open model" : "Open model · " + run_id.split("_").pop()) : (research || models.length > 0) && step.node_refs.length > 1 ? `Open ${node_id}` : "Open result"}
      </button>
    ));
    const files = step.artifact_refs.map(({ run_id, artifact_id, report_format }) => {
      const key = `${run_id}:${artifact_id}`;
      const isLedger = step.operation_id === "quant.replay" && artifact_id.startsWith("quant_replay_ledger_");
      const report = report_format === "html";
      return <span key={key}>
        {!isLedger && (!report_format || report) && <button type="button" className="op-link" aria-expanded={shown?.key === key} onClick={() => void show(run_id, artifact_id, report)}>
          {report ? "View report" : (research || models.length > 0) && step.artifact_refs.length > 1 ? `View ${artifact_id}` : "View saved result"}
        </button>}
        <a className="op-link" href={artifactUrl(projectRoot, run_id, artifact_id)} target="_blank" rel="noreferrer">
          {report_format ? `Download ${downloadLabel[report_format]}` : isLedger ? "Download full ledger CSV" : "Download"}
        </a>
      </span>;
    });
    if (!research && !models.length) return <span className="op-outcome__actions">{nodes}{files}</span>;
    const primary = nodes.filter((_, i) => nodes.length === 1 || step.node_refs[i].model);
    const more = nodes.filter((_, i) => nodes.length > 1 && !step.node_refs[i].model);
    const hasReport = step.artifact_refs.some((file) => file.report_format);
    step.artifact_refs.forEach(({ run_id, artifact_id, report_format }, index) => {
      const list = report_format || (!hasReport && evidence.has(`${run_id}:${artifact_id}`)) ? primary : more;
      list.push(files[index]);
    });
    if (!primary.length && more.length) primary.push(...more.splice(0, 1));
    return (
      <div className="op-outcome__research">
        {primary.length > 0 && <div className="op-outcome__actions">{primary}</div>}
        {more.length > 0 && (
          <details>
            <summary>More results ({more.length})</summary>
            <div className="op-outcome__actions">{more}</div>
          </details>
        )}
      </div>
    );
  };

  return (
    <section className="op-outcome" aria-label="Analysis preview and results" data-status={outcome.status}>
      <h3 ref={heading} tabIndex={-1} className="op-outcome__status">
        {outcome.calculation ? CALCULATION_LABEL[outcome.calculation.state] : statusLabel(outcome.status)}
      </h3>
      {outcome.expected_effect.length > 0 && (
        <ul className="op-outcome__effects">{outcome.expected_effect.map((line, i) => <li key={i}>{line}</li>)}</ul>
      )}
      {risks.length > 0 && (
        <ul className="op-outcome__risks" aria-label="Check before running">{risks.map((line, i) => <li key={i}>{line}</li>)}</ul>
      )}
      {error && <p role="alert">{error}</p>}
      {outcome.status === "awaiting_confirmation" ? (
        <button type="button" className="op-primary" disabled={busy} onClick={onConfirm}>Confirm analysis</button>
      ) : outcome.next_actions?.includes("resume_in_workbench") && (
        <button type="button" className="op-primary" disabled={busy} onClick={onConfirm}>Resume analysis</button>
      )}
      {onRetry && outcome.steps.some((step) => step.calculation?.state === "failed") && (
        <button type="button" className="op-secondary" disabled={busy} onClick={onRetry}>Try again</button>
      )}
      {fitRuns.length > 1 && <CrossRunTable key={outcome.request_id} projectRoot={projectRoot} runIds={fitRuns} compareFirstPair />}
      {outcome.steps.length > 0 && (
        <ol className="op-outcome__steps">
          {outcome.steps.map((step) => (
            <li key={step.step_id} data-status={step.status}>
              <div className="op-outcome__step">
                <span className="op-outcome__name">{step.display_name ?? name(step.operation_id)}</span>
                <span className="op-chip" data-status={step.calculation?.state ?? step.status}>
                  {step.calculation && step.calculation.state !== "pending" ? CALCULATION_LABEL[step.calculation.state] : statusLabel(step.status)}
                </span>
                {actions(step)}
              </div>
              {step.error && !explained(step.calculation) ? <p role="alert">{step.error}</p> : (
                <CalculationNote calculation={step.calculation}
                  offered={(id) => !busy && operations.some((op) => op.id === id && op.execution.kind === "workflow")}
                  onUse={onUseMethod && ((id) => onUseMethod(step.step_id, id))} />
              )}
              {step.artifact_refs.map((artifact) => {
                const key = `${artifact.run_id}:${artifact.artifact_id}`;
                if (shown?.key !== key) return null;
                if (shown.pending) return <p key={key} role="status">Loading…</p>;
                if (shown.html !== undefined) return <ReportPreview key={key} html={shown.html} />;
                if (shown.error) return <p key={key} role="alert">{shown.error}</p>;
                if (shown.download) return <p key={key} className="op-note">This result is a file; use Download to open it.</p>;
                return <ResultValue key={key} value={shown.value} />;
              })}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
