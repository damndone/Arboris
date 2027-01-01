import "./regressionTable.css";
import { aggregateTarget, fittedLabel, parameterLabel, parameterRole } from "../format/terms";
import type { CoefficientRecord, ModelResult } from "../api";
import { sampleCounts } from "../format/inference";
import { coefficientLimits, formatEstimate, formatInterval, formatPValue, intervalLabel } from "../format/numbers";

export type SignificanceLevels = Record<string, number>;

export const DEFAULT_SIGNIFICANCE_LEVELS: SignificanceLevels = {
  "***": 0.01,
  "**": 0.05,
  "*": 0.1,
};

export type RegressionCell = CoefficientRecord & {
  significance: string;
};

export type RegressionTablePacket = {
  payload_schema: "workbench.regression-table";
  schema_version: 1;
  models: Array<{
    id: string;
    label: string;
    nobs?: number | null;
    nobs_basis?: string;
    n_rows?: number | null;
    r_squared?: number | null;
    confidence_label?: string;
  }>;
  rows: Array<{
    term: string;
    label: string;
    structural?: boolean;
    models: Record<string, RegressionCell | null>;
  }>;
  significance: {
    cutoffs: SignificanceLevels;
    legend: string;
  };
  /** Present when the columns are the groups of one by-group run. */
  byGroup?: string[];
};

type DifferenceTest = { label?: string; statistic?: number; df_num?: number; df_den?: number | null; p_value?: number; distribution?: string; status?: string };
type ByGroupBlock = {
  column?: string;
  key?: string;
  n_groups?: number;
  not_estimable?: Array<{ key?: string; nobs?: number; reason?: string }>;
  difference_tests?: { status?: string; reason?: string; reference_group?: string; tests?: DifferenceTest[] };
};

/** What a reader of separate groups' columns must also see: the groups left out, and the tests of a difference. */
function byGroupNotes(modelResults: readonly ModelResult[]): string[] | null {
  const block = (modelResults.find((model) => (model as { by_group?: unknown }).by_group) as { by_group?: ByGroupBlock } | undefined)?.by_group;
  if (!block?.column) return null;
  const notes = [
    `Estimated separately for each group of ${block.column} (${modelResults.length} of ${block.n_groups ?? modelResults.length} groups). Columns side by side are not a test of a difference.`,
  ];
  for (const item of block.not_estimable ?? []) {
    notes.push(`Not estimated: ${block.column} = ${item.key} (${item.nobs} rows): ${item.reason}`);
  }
  const differences = block.difference_tests;
  if (differences?.status === "estimated") {
    for (const test of differences.tests ?? []) {
      if (test.statistic === undefined) continue;
      const df = test.distribution === "F" ? `F(${test.df_num}, ${test.df_den})` : `χ²(${test.df_num})`;
      notes.push(`Group difference — ${test.label}: ${df} = ${formatEstimate(test.statistic)}, p ${formatPValue(test.p_value).startsWith("<") ? "" : "= "}${formatPValue(test.p_value)}`);
    }
  } else if (differences?.reason) {
    notes.push(`Group-difference test not available: ${differences.reason}`);
  }
  return notes;
}

/** A by-group result's header names its group: "ols [language = English]". */
function groupedLabel(label: string, model: object): string {
  const block = (model as { by_group?: { column?: string; key?: string } }).by_group;
  return block?.column ? `${label} [${block.column} = ${block.key ?? ""}]` : label;
}

export function buildRegressionTablePacket(
  modelResults: readonly ModelResult[],
  significanceLevels: SignificanceLevels = DEFAULT_SIGNIFICANCE_LEVELS,
  variableLabels: Readonly<Record<string, string>> = {},
): RegressionTablePacket {
  const orderedCutoffs = Object.entries(significanceLevels)
    .map(([marker, cutoff]) => [marker, Number(cutoff)] as const)
    .sort((left, right) => left[1] - right[1]);
  const models = modelResults.map((model) => {
    const id = model.model_id;
    const {units, rows, unknown} = sampleCounts(model);
    return {
      id,
      label: groupedLabel(fittedLabel(model) || model.model_type || id, model),
      nobs: units ?? unknown ?? rows,
      ...(units ? {nobs_basis: "units", n_rows: rows} : unknown ? {nobs_basis: "unknown"} : {}),
      r_squared: model.r_squared,
      confidence_label: intervalLabel(model),
    };
  });
  const rowsByTerm = new Map<string, RegressionTablePacket["rows"][number]>();

  modelResults.forEach((model) => {
    Object.entries(model.coefficients ?? {}).forEach(([term, coefficient]) => {
      const role = parameterRole(model, term) ?? (modelResults.length > 1 && aggregateTarget(model) ? "aggregate" : undefined);
      const key = JSON.stringify([term, role === "slope" ? null : role, role === "aggregate" ? aggregateTarget(model) : null]);
      const row = rowsByTerm.get(key) ?? {
        term,
        label: parameterLabel(term, role, variableLabels[term], model),
        ...(role && role !== "slope" ? {structural: true} : {}),
        models: Object.create(null),
      };
      row.models[model.model_id] = {
        ...coefficient,
        significance: significanceMarker(coefficient.p_value, orderedCutoffs),
      };
      rowsByTerm.set(key, row);
    });
  });

  const byGroup = byGroupNotes(modelResults);
  return {
    payload_schema: "workbench.regression-table",
    schema_version: 1,
    models,
    ...(byGroup ? { byGroup } : {}),
    rows: [...rowsByTerm.values()].map((row) => ({
      ...row,
      models: Object.fromEntries(
        models.map((model) => [model.id, row.models[model.id] ?? null]),
      ),
    })),
    significance: {
      cutoffs: Object.fromEntries(orderedCutoffs),
      legend: orderedCutoffs
        .map(([marker, cutoff]) => `${marker} p < ${cutoff}`)
        .join("; "),
    },
  };
}

function significanceMarker(
  pValue: number | null | undefined,
  orderedCutoffs: readonly (readonly [string, number])[],
): string {
  if (pValue === null || pValue === undefined || !Number.isFinite(pValue)) {
    return "";
  }
  return orderedCutoffs.find(([, cutoff]) => pValue < cutoff)?.[0] ?? "";
}

function displayInterval(cell: RegressionCell): string {
  const bounds = coefficientLimits(cell);
  return bounds ? formatInterval(...bounds) : "—";
}

export function RegressionTable({
  packet,
  showModelIds = true,
}: {
  packet: RegressionTablePacket;
  /** Off when the labels already tell the models apart. */
  showModelIds?: boolean;
}) {
  if (packet.rows.length === 0) return null;
  const counts = packet.models.map(sampleCounts);
  const fit = [
    {label: "Units", values: counts.map(count => formatEstimate(count.units))},
    {label: counts.some(count => count.units || count.unknown) ? "Rows" : "Observations",
      values: counts.map(count => formatEstimate(count.rows))},
    {label: "Sample size (basis unverified)", values: counts.map(count => formatEstimate(count.unknown))},
    {label: "R²", values: packet.models.map(model => formatEstimate(model.r_squared))},
  ].filter(({ values }) => values.some((value) => value !== "—"));

  return (
    <section aria-label="Regression evidence" data-testid="regression-evidence" className="regression">
      <table data-testid="regression-table" className="regression__table">
        <thead>
          <tr>
            <th rowSpan={2}>Term</th>
            {packet.models.map((model) => (
              <th key={model.id} colSpan={4} className="regression__model" title={model.id}>
                {showModelIds ? `${model.label} (${model.id})` : model.label}
              </th>
            ))}
          </tr>
          <tr>
            {packet.models.flatMap((model) => [
              <th key={`${model.id}-estimate`}>Estimate</th>,
              <th key={`${model.id}-se`}>Std. error</th>,
              <th key={`${model.id}-p`}>p-value</th>,
              <th key={`${model.id}-ci`}>{model.confidence_label ?? "95% CI"}</th>,
            ])}
          </tr>
        </thead>
        <tbody>
          {packet.rows.map((row, index) => (
            <tr key={`${index}:${row.term}`}>
              <th scope="row" title={row.structural ? undefined : row.term}
                className={row.structural ? "regression__target" : undefined}>
                {row.structural || row.label === row.term || row.label.endsWith(` · ${row.term}`)
                ? row.label : `${row.label} (${row.term})`}</th>
              {packet.models.flatMap((model) => {
                const cell = row.models[model.id];
                return [
                  <td key={`${model.id}-${row.term}-estimate`} title={cell?.source_id ? `source: ${cell.source_id}` : undefined}>
                    {cell ? formatEstimate(cell.estimate) : "—"}{cell?.significance ? ` ${cell.significance}` : ""}
                    {cell?.source_id && <small className="visually-hidden">source: {cell.source_id}</small>}
                  </td>,
                  <td key={`${model.id}-${row.term}-se`}>{cell ? formatEstimate(cell.std_error) : "—"}</td>,
                  <td key={`${model.id}-${row.term}-p`}>{cell ? formatPValue(cell.p_value) : "—"}</td>,
                  <td key={`${model.id}-${row.term}-ci`}>{cell ? displayInterval(cell) : "—"}</td>,
                ];
              })}
            </tr>
          ))}
        </tbody>
        {fit.length > 0 && (
          <tfoot>
            {fit.map(({ label, values }) => (
              <tr key={label}>
                <th scope="row">{label}</th>
                {packet.models.map((model, index) => <td key={model.id} colSpan={4} className="regression__fit">{values[index]}</td>)}
              </tr>
            ))}
          </tfoot>
        )}
      </table>
      <p className="regression__note">Significance: {packet.significance.legend}</p>
      {packet.byGroup ? (
        <div data-testid="regression-by-group" role="note" className="regression__note">
          {packet.byGroup.map((note) => (
            <div key={note}>{note}</div>
          ))}
        </div>
      ) : null}
    </section>
  );
}
