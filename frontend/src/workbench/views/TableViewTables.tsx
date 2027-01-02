import { fittedLabel, parameterLabel, parameterRole } from "../../format/terms";
import { CoefficientDetails } from "../../workspace/result/CoefficientDetails";
import type { ModelResult, PostEstimationResult } from "../../api";
import { buildRepeatedMeasuresViewModel } from "../repeatedMeasures/repeatedMeasuresViewModel";
import { buildRegressionTablePacket, RegressionTable } from "../../report/RegressionTable";
import type { SignificanceLevels } from "../../report/RegressionTable";
import { formatCount, formatPValue } from "../../format/numbers";
import { CalculationNote } from "../../workspace/result/CalculationNote";
import { FitStatistics } from "../../workspace/result/FitStatistics";
import { coefficientRows, coefficientScale, fitStats } from "../../workspace/result/resultModel";
import { intervalLabel } from "../../format/numbers";
import { PostEstimationFields } from "../../workspace/result/PostEstimationResults";
import { describeInference, describeSuppressedInference, nobsBasis } from "../../format/inference";
import { fmt, groupLabel, humanize, notEstimableGroups, pooledDf, confidenceIntervalText, POST_ESTIMATION_LABELS, EMPTY_VARIABLE_LABELS, STAR_MARKERS, type TableOneRow } from "./tableViewData";
import { ResultSection } from "./ResultSection";

export function SignificanceControls({
  levels,
  onChange,
}: {
  levels: SignificanceLevels;
  onChange: (marker: string, value: number) => void;
}) {
  const labels: Record<string, string> = {
    "***": "Three-star cutoff",
    "**": "Two-star cutoff",
    "*": "One-star cutoff",
  };
  return (
    <span className="rs-card__actions" data-testid="table-view-regression-stars" role="group" aria-label="Significance stars">
      {STAR_MARKERS.map((marker) => (
        <label key={marker} className="rs-stars">
          {marker} p &lt;
          <input
            aria-label={labels[marker]}
            type="number"
            min="0"
            max="1"
            step="0.01"
            value={levels[marker] ?? ""}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next) && next >= 0 && next <= 1) onChange(marker, next);
            }}
          />
        </label>
      ))}
    </span>
  );
}

export function TableOnePreview({ rows, id, unweighted }: { rows: readonly TableOneRow[]; id?: string; unweighted?: boolean }) {
  if (rows.length === 0) return null;
  return (
    <ResultSection id={id} testId="table-view-table-1"
      title={unweighted ? "Descriptive statistics · Unweighted sample" : "Descriptive statistics"} count={rows.length}>
      <div className="wb-result-table-scroll" data-testid="table-view-table-1-scroll" tabIndex={0} aria-label="Table 1 scroll region">
        <table className="rs-table">
          <thead>
            <tr><th>Variable</th><th>N</th><th>Missing</th><th>Mean</th><th>SD</th></tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.column}>
                <th scope="row">{row.label === row.column ? row.column : `${row.label} (${row.column})`}</th>
                <td>{formatCount(row.count)}</td>
                <td>{formatCount(row.missing)}</td>
                <td>{typeof row.mean === "string" ? row.mean : fmt(row.mean)}</td>
                <td>{row.std == null ? "—" : fmt(row.std)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </ResultSection>
  );
}

export function PostEstimationResultTable({ entry }: { entry: PostEstimationResult }) {
  return (
    <div className="rs-part wb-table-post-estimation" data-testid={`post-estimation-${entry.artifact_id}`}>
      <div className="rs-part__head" title={`step ${entry.workflow_step_id} · model run ${entry.model_run_id}`}>
        <strong>{POST_ESTIMATION_LABELS[entry.operation_id] ?? entry.title ?? humanize(entry.operation_id.split(".").pop() ?? entry.operation_id)}</strong>
      </div>
      <div className="rs-part__body">
        <CalculationNote calculation={entry.calculation} />
        <PostEstimationFields entry={entry} />
      </div>
    </div>
  );
}

export function CoefficientTable({
  model,
  termLabels = EMPTY_VARIABLE_LABELS,
}: {
  model: ModelResult;
  termLabels?: Readonly<Record<string, string>>;
}) {
  const repeatedMeasures = buildRepeatedMeasuresViewModel(model);
  const rows = repeatedMeasures.kind === "complete"
    ? [[repeatedMeasures.primaryCoefficient.result_id, repeatedMeasures.primaryCoefficient] as const]
    : Object.entries(model.coefficients ?? {});
  const pooled = rows.some(([, c]) => typeof (c as { fmi?: unknown }).fmi === "number");
  const diagnostics = repeatedMeasures.kind === "complete"
    ? repeatedMeasures.diagnostics.map((diagnostic) => diagnostic.code)
    : [];
  const fit = [
    model.nobs !== undefined && `n=${formatCount(model.nobs)}${nobsBasis(model)}`,
    model.r_squared != null && `R²=${fmt(model.r_squared)}`,
    model.r_squared_adj != null && `adj. R²=${fmt(model.r_squared_adj)}`,
  ].filter(Boolean).join(" · ");
  const inference = describeInference(model);
  const suppressed = describeSuppressedInference(model);
  const skippedGroups = notEstimableGroups(model);
  const scale = coefficientScale(model);
  return (
    <div className="rs-part">
      <div className="rs-part__head">
        <strong title={model.model_id}>{[fittedLabel(model) || [model.model_id, model.model_type].filter(Boolean).join(" · "),
          groupLabel(model)].filter(Boolean).join(" · ")}</strong>
        {scale && <span>{scale}</span>}
        {fit && <span>{fit}</span>}
        {inference && <span data-testid="table-view-inference">{inference}</span>}
        {skippedGroups && <span data-testid="table-view-not-estimable-groups" role="note">{skippedGroups}</span>}
        {suppressed && <span data-testid="table-view-inference-suppressed" role="note" className="rs-caution">{suppressed}</span>}
        {diagnostics.length > 0 && <span data-testid="table-view-lmm-diagnostics" className="rs-caution">Diagnostic: {diagnostics.join(", ")}</span>}
      </div>
      <div className="wb-result-table-scroll" data-testid="table-view-coefficient-scroll" tabIndex={0} aria-label="Coefficient table scroll region">
        <table className="rs-table rs-coefficients">
          <thead>
            <tr>
              <th>Term</th><th>Estimate</th><th>Std. error</th><th>p-value</th><th>{intervalLabel(model)}</th>
              {pooled ? <th title="Barnard-Rubin degrees of freedom">df</th> : null}
              {pooled ? <th title="Fraction of missing information">FMI</th> : null}
            </tr>
          </thead>
          <tbody>
            {rows.map(([term, c]) => (
              <tr key={term}>
                <th scope="row" title={term}>{parameterLabel(term, parameterRole(model, term), termLabels[term], model)}</th>
                <td>{fmt(c.estimate)}</td>
                <td>{fmt(c.std_error)}</td>
                <td>{("p_value_display" in c ? c.p_value_display : undefined) ?? formatPValue(c.p_value)}</td>
                <td>{confidenceIntervalText(c)}</td>
                {pooled ? <td>{pooledDf(c)}</td> : null}
                {pooled ? <td>{fmt((c as { fmi?: number | null }).fmi)}</td> : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <CoefficientDetails model={model} rows={coefficientRows(model, termLabels)}/>
      <FitStatistics stats={fitStats(model, {likelihoodOnly: true})}
        reason={(model as {criteria_unavailable?: unknown}).criteria_unavailable}/>
    </div>
  );
}

export function RegressionTablePreview({
  models,
  significanceLevels,
  variableLabels,
}: {
  models: readonly ModelResult[];
  significanceLevels: SignificanceLevels;
  variableLabels: Readonly<Record<string, string>>;
}) {
  const packet = buildRegressionTablePacket(
    models,
    significanceLevels,
    variableLabels,
  );
  if (packet.rows.length === 0) return null;

  return (
    <div data-testid="table-view-regression-table">
      <div className="wb-result-table-scroll" data-testid="table-view-regression-table-scroll" tabIndex={0} aria-label="Regression table scroll region">
        <RegressionTable packet={packet} />
      </div>
    </div>
  );
}
