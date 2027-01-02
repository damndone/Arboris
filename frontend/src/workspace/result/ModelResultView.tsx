// v1.9.0 — the result, first (design spec §8.3.1, stage "Result" view).
// For a model step the stage leads with what the researcher came for: the
// key estimate with its interval, every coefficient, fit, and whether the
// result is ready to interpret. Everything else (rerun with changes, compare,
// roles, lineage, script export, info) follows below, unchanged.

import { useContext, useEffect, useState } from "react";
import { fetchRunDetail, type RunDetail } from "../../api";
import type { GraphViewNode } from "../../lineage/api/graphViewTypes";
import { formatEstimate, formatPValue, intervalLabel } from "../../format/numbers";
import {
  averageDerivatives,
  checkSummary,
  coefficientCaption,
  coefficientRows,
  isEffectTerm,
  fitStats,
  inferenceLine,
  keyCoefficient,
  modelIdOf,
  pendingChoices,
  pickModelResult,
  type CoefficientRow,
} from "./resultModel";
import { describeSuppressedInference } from "../../format/inference";
import { IntervalPlot } from "./IntervalPlot";
import { CoefficientDetails } from "./CoefficientDetails";
import { FitStatistics } from "./FitStatistics";
import "./modelResult.css";
import {ResultSelection} from "./ResultSelection";
import {ResultActions} from "./ResultActions";
import {modelTests, PostEstimationResults} from "./PostEstimationResults";
import {DetailNavigationContext} from "../../lineage/detail/detailSlots";
import {useCompletedOperation} from "../../workbench/agent/useCompletedOperation";
import {EngineProvenanceNotice, MethodNotice} from "../../runResult/EngineProvenanceNotice";
import {ModelIVDiagnostics} from "./ModelIVDiagnostics";

type Load = { status: "loading" } | { status: "error"; message: string } | { status: "ready"; detail: RunDetail };

function useRunDetail(projectRoot: string, runId: string, revision: number): Load {
  const completedOperation = useCompletedOperation();
  const [load, setLoad] = useState<Load>({ status: "loading" });
  useEffect(() => {
    let live = true;
    // A refresh must not unmount an open operation or its completed receipt.
    fetchRunDetail(projectRoot, runId)
      .then((detail) => live && setLoad({ status: "ready", detail }))
      .catch((error: unknown) => live && setLoad({ status: "error", message: error instanceof Error ? error.message : String(error) }));
    return () => {
      live = false;
    };
  }, [projectRoot, runId, revision, completedOperation]);
  return load;
}

const pText = (row: CoefficientRow) => row.pDisplay ?? formatPValue(row.p);

function EstimateTable({rows, levelText, current, valueLabel}: {
  rows: CoefficientRow[]; levelText: string; current?: string; valueLabel: string;
}) {
  return (
    <div className="ws-result__table-scroll">
      <table className="ws-result__table">
        <thead>
          <tr>
            <th scope="col">Term</th>
            <th scope="col">{valueLabel}</th>
            <th scope="col" data-col="se">SE</th>
            <th scope="col">{levelText}</th>
            <th scope="col">p</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.term} aria-current={row.term === current ? "true" : undefined}>
              <th scope="row" title={row.term !== row.label ? row.term : undefined}>{row.label}</th>
              <td>{formatEstimate(row.estimate)}</td>
              <td data-col="se">{formatEstimate(row.se)}</td>
              <td>{row.ciLow === null || row.ciHigh === null ? "—"
                : `${formatEstimate(row.ciLow)} to ${formatEstimate(row.ciHigh)}`}</td>
              <td>{pText(row)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ModelResultView({ projectRoot, runId, node, onRefresh }: { projectRoot: string; runId: string; node: GraphViewNode; onRefresh?: () => void }) {
  const [revision, setRevision] = useState(0);
  const reveal = useContext(DetailNavigationContext);
  const load = useRunDetail(projectRoot, runId, revision);
  if (load.status === "loading") return <p className="ws-result__note ui-wait" aria-live="polite">Loading the result…</p>;
  if (load.status === "error") return <p className="ws-result__note" role="alert">The result could not be loaded: {load.message}</p>;

  const detail = load.detail;
  const result = pickModelResult(detail, modelIdOf(node));
  if (!result) return null;
  const rows = coefficientRows(result, detail.term_labels);
  const key = keyCoefficient(rows, result);
  const derivatives = averageDerivatives(result, rows);
  const slopes = rows.filter(isEffectTerm);
  const record = result as unknown as Record<string, unknown>;
  const levelText = intervalLabel(result);
  const checks = checkSummary(detail);
  const choices = pendingChoices(node.decisions);
  const stats = fitStats(result);
  const suppressed = describeSuppressedInference(result);
  const inference = suppressed ?? inferenceLine(result);
  const tests = modelTests(detail.post_estimation_results ?? [], runId, modelIdOf(node)!);

  return (
    <><ResultActions projectRoot={projectRoot} runId={runId} modelId={modelIdOf(node)!} label={node.title}
      onRefresh={() => {setRevision(value => value + 1);onRefresh?.();}}/>
    <ResultSelection runId={runId} modelId={modelIdOf(node)!}><article className="ws-result" aria-label="Result" id="ws-result">
      <div className="ws-result__chips">
        {checks && (
          <span className="ws-chip" data-status={checks.status}>
            {checks.label}
          </span>
        )}
        {choices.length > 0 && (
          <button
            type="button"
            className="ws-chip ws-chip--button"
            data-status="caution"
            title="Go to Decisions to confirm or change"
            onClick={() => reveal("decision")}
          >
            Needs your choice: {choices.join(" · ")}
          </button>
        )}
      </div>

      <MethodNotice model={result}/>
      <EngineProvenanceNotice modelId={result.model_id} value={result.engine_provenance}/>

      {key && (
        <div className="ws-result__lead">
          <div className="ws-result__number">
            <p className="ws-result__caption">
              {coefficientCaption(key, result)}
            </p>
            <p className="ws-result__key">{formatEstimate(key.estimate)}</p>
            {!suppressed && <p className="ws-result__interval">
              SE {formatEstimate(key.se)} · {key.ciLow === null || key.ciHigh === null ? "Interval unavailable"
                : `${levelText} ${formatEstimate(key.ciLow)} to ${formatEstimate(key.ciHigh)}`} · p {pText(key)}
            </p>}
          </div>
          {!suppressed && slopes.length > 0 && <IntervalPlot rows={slopes} highlight={key.term} levelText={levelText} />}
        </div>
      )}

      {inference && <p className="ws-result__provenance">{inference}</p>}

      <section className="ws-result__section" aria-labelledby="ws-coefficients" id="ws-section-coefficients">
        <h2 id="ws-coefficients" className="ws-result__heading">Coefficients</h2>
        <EstimateTable rows={rows} levelText={levelText} current={key?.term} valueLabel="Estimate"/>
        <CoefficientDetails model={result} rows={rows}/>
        {derivatives && <details className="ws-result__effects">
          <summary className="ws-result__heading">Average derivatives · {derivatives.target}</summary>
          <EstimateTable rows={derivatives.rows} levelText="Interval" valueLabel="Derivative"/>
        </details>}
      </section>

      {(stats.length > 0 || typeof record.criteria_unavailable === "string") && (
        <section className="ws-result__section" aria-labelledby="ws-fit" id="ws-section-fit">
          <h2 id="ws-fit" className="ws-result__heading">Fit</h2>
          <FitStatistics stats={stats} reason={record.criteria_unavailable}/>
        </section>
      )}

      {checks && (
        <section className="ws-result__section" aria-labelledby="ws-checks" id="ws-section-checks">
          <h2 id="ws-checks" className="ws-result__heading">Checks</h2>
          {checks.reasons.length > 0 ? (
            <ul className="ws-result__reasons">
              {checks.reasons.map((reason) => (
                <li key={reason} data-status={checks.status}>{reason}</li>
              ))}
            </ul>
          ) : (
            <p className="ws-result__muted">No blocking issues, warnings or cautions were found for this model.</p>
          )}
        </section>
      )}
      {result.model_type === "iv_2sls" && <ModelIVDiagnostics key={JSON.stringify([projectRoot, runId, result.model_id])}
        projectRoot={projectRoot} runId={runId} modelId={result.model_id}/>}
      {tests.length > 0 && (
        <section className="ws-result__section" aria-labelledby="ws-tests">
          <h2 id="ws-tests" className="ws-result__heading">Tests</h2>
          <PostEstimationResults entries={tests}/>
        </section>
      )}
    </article></ResultSelection></>
  );
}
