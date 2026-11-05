// v1.9.0 — a saved result, read rather than dumped: records become tables,
// objects become labelled lists, numbers keep six significant digits. The
// exact JSON stays one click away for anyone who needs it verbatim.

import { useState, type ReactNode } from "react";
import "./operations.css";

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

const MAX_ROWS = 200;
const MAX_DEPTH = 4;
const numberFormat = new Intl.NumberFormat("en", { maximumSignificantDigits: 6 });

const isRecord = (value: Json): value is { [key: string]: Json } => typeof value === "object" && value !== null && !Array.isArray(value);
const isScalar = (value: Json) => value === null || typeof value !== "object";

export function label(key: string): string {
  const words = key.replace(/[_.]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : key;
}

const smallFormat = new Intl.NumberFormat("en", { notation: "scientific", maximumSignificantDigits: 3 });

export function formatScalar(value: Json): string {
  if (value === null) return "—";
  if (typeof value === "number") {
    if (Number.isInteger(value) && Math.abs(value) < 1e15) return value.toLocaleString("en");
    // Tiny values (p-values above all) keep their magnitude instead of rounding to 0.
    return value !== 0 && Math.abs(value) < 1e-4 ? smallFormat.format(value) : numberFormat.format(value);
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

/** A record that reads as one table row: scalars, lists of scalars, and one
 *  level of flat sub-records (`effect: {r}` becomes the column "Effect r"). */
function flatRow(row: Json): { [key: string]: Json } | null {
  if (!isRecord(row)) return null;
  const flat: { [key: string]: Json } = {};
  for (const [key, value] of Object.entries(row)) {
    if (isScalar(value)) flat[key] = value;
    else if (Array.isArray(value) && value.every(isScalar)) flat[key] = value.map(formatScalar).join(", ");
    else if (isRecord(value) && Object.values(value).every(isScalar)) {
      for (const [sub, inner] of Object.entries(value)) flat[`${key} ${sub}`] = inner;
    } else return null;
  }
  return flat;
}

const empty = (value: Json | undefined) => value === undefined || value === null || value === "";

function Table({ rows }: { rows: Array<{ [key: string]: Json }> }) {
  const columns = [...new Set(rows.flatMap((row) => Object.keys(row)))].filter((column) => rows.some((row) => !empty(row[column])));
  return (
    <div className="op-result__table">
      <table>
        <thead>
          <tr>{columns.map((column) => <th key={column} scope="col">{label(column)}</th>)}</tr>
        </thead>
        <tbody>
          {rows.slice(0, MAX_ROWS).map((row, index) => (
            <tr key={index}>
              {columns.map((column) => (
                <td key={column} data-numeric={typeof row[column] === "number" || undefined}>{formatScalar(row[column] ?? null)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > MAX_ROWS && <p className="op-result__more">First {MAX_ROWS} of {rows.length.toLocaleString("en")} rows.</p>}
    </div>
  );
}

function Value({ value, depth }: { value: Json; depth: number }): ReactNode {
  if (isScalar(value)) return <span data-numeric={typeof value === "number" || undefined}>{formatScalar(value)}</span>;
  if (depth >= MAX_DEPTH) return <code>{JSON.stringify(value)}</code>;
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="op-result__none">None</span>;
    if (value.every(isScalar)) return <span>{value.map(formatScalar).join(", ")}</span>;
    const rows = value.map(flatRow);
    if (rows.every((row) => row !== null)) return <Table rows={rows as Array<{ [key: string]: Json }>} />;
    return (
      <ol className="op-result__list">
        {value.slice(0, MAX_ROWS).map((item, index) => <li key={index}><Value value={item} depth={depth + 1} /></li>)}
      </ol>
    );
  }
  // What was computed reads before how it was computed.
  const entries = Object.entries(value).sort(([a], [b]) => Number(/^results?$/.test(b)) - Number(/^results?$/.test(a)));
  if (entries.length === 0) return <span className="op-result__none">None</span>;
  return (
    <dl className="op-result__fields">
      {entries.map(([key, item]) => (
        <div key={key} data-block={!isScalar(item) || undefined}>
          <dt>{label(key)}</dt>
          <dd><Value value={item} depth={depth + 1} /></dd>
        </div>
      ))}
    </dl>
  );
}

function ResearchCurve({ title, values, lower, upper }: {
  title: string; values: number[]; lower?: number[]; upper?: number[];
}) {
  const all = [...values, ...(lower ?? []), ...(upper ?? [])];
  const scale = Math.max(...all.map(Math.abs)) || 1;
  const min = Math.min(...all) / scale;
  const max = Math.max(...all) / scale;
  const x = (i: number) => 16 + 488 * i / Math.max(1, values.length - 1);
  const y = (v: number) => max === min ? 70 : 125 - 110 * (v / scale - min) / (max - min);
  const points = (series: number[]) => series.map((v, i) => [x(i), y(v)]);
  return (
    <figure className="op-result__curve">
      <svg viewBox="0 0 520 140" role="img" aria-label={title}>
        {lower && upper && <polygon className="op-result__band" points={[...points(upper), ...points(lower).reverse()].join(" ")} />}
        {values.length === 1 && lower && upper && <line className="op-result__line" x1={x(0)} x2={x(0)} y1={y(lower[0])} y2={y(upper[0])} />}
        {values.length === 1
          ? <circle className="op-result__dot" cx={x(0)} cy={y(values[0])} r={4} />
          : <polyline className="op-result__line" points={points(values).join(" ")} />}
      </svg>
      <figcaption>{title} · range {formatScalar(Math.min(...all))} to {formatScalar(Math.max(...all))}</figcaption>
    </figure>
  );
}

const numberArray = (value: Json | undefined): value is number[] =>
  Array.isArray(value) && value.length > 0 && value.every(item => typeof item === "number" && Number.isFinite(item));

function Forecast({ value, title }: { value: Json; title: string }) {
  if (!isRecord(value)) return null;
  const { time, mean, lower, upper } = value;
  if (!numberArray(mean) || !numberArray(lower) || !numberArray(upper) || !Array.isArray(time)
      || [lower.length, upper.length, time.length].some(length => length !== mean.length)) return null;
  const rows = mean.map((prediction, i) => ({ time: time[i], prediction, lower: lower[i], upper: upper[i] }));
  return <section>
    <h4>{title}</h4>
    <ResearchCurve title="Forecast with prediction intervals" values={mean} lower={lower} upper={upper} />
    <Table rows={rows} />
  </section>;
}

function DeferredDetails({ title, children }: { title: string; children: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  return <details className="op-result__raw" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{title}</summary>
    {open && children()}
  </details>;
}

function LocalDetail({ value }: { value: { [key: string]: Json } }) {
  const { forecast, holdout_forecast, holdout_origin_time, series, trace, latest_covariance, split_times, prediction_basis } = value;
  const rows = series && isRecord(series) && Array.isArray(series.rows) ? series.rows.filter(isRecord) : [];
  const equity = rows.map(row => row.ending_equity);
  const risk = rows.map(row => numberArray(row.volatility) ? Math.max(...row.volatility) : null);
  return <div className="op-result__details">
    {forecast && <Forecast value={forecast} title="Future forecast" />}
    {holdout_forecast && <DeferredDetails title="Holdout forecast">
      {() => <>
        {holdout_origin_time != null && <p>Training cutoff {formatScalar(holdout_origin_time)}</p>}
        <Forecast value={holdout_forecast} title="Fixed-origin holdout" />
      </>}
    </DeferredDetails>}
    {trace && isRecord(trace) && <DeferredDetails title="Filter diagnostics">
      {() => <Value value={trace} depth={0} />}
    </DeferredDetails>}
    {series && isRecord(series) && numberArray(equity) && <section>
      <h4>Simulated portfolio</h4>
      <ResearchCurve title="Portfolio equity" values={equity} />
      {series.truncated && <p className="op-result__more">
        {rows.length} of {formatScalar(series.total_rows)} periods displayed. Metrics use all periods.
      </p>}
      <Table rows={rows.map(row => ({
        end_time: row.end_time, ending_equity: row.ending_equity,
        fees: row.fees, net_return: row.net_return, drawdown: row.drawdown,
      }))} />
    </section>}
    {numberArray(risk) && <section>
      <h4>Rolling volatility</h4>
      <ResearchCurve title="Highest asset volatility in each displayed window" values={risk} />
      {series && isRecord(series) && series.truncated && <p className="op-result__more">
        {rows.length} of {formatScalar(series.total_rows)} windows displayed. Metrics use all complete windows.
      </p>}
      <Table rows={rows.map((row, index) => ({ time: row.time, maximum_volatility: risk[index] }))} />
    </section>}
    {latest_covariance && isRecord(latest_covariance) && <DeferredDetails title="Latest covariance matrix">
      {() => <CovarianceTable value={latest_covariance} />}
    </DeferredDetails>}
    {prediction_basis && <DeferredDetails title="Reproduce predictions">
      {() => <Value value={{ split_times: split_times ?? null, prediction_basis }} depth={0} />}
    </DeferredDetails>}
  </div>;
}

function CovarianceTable({ value }: { value: { [key: string]: Json } }) {
  const { columns, matrix } = value;
  if (!Array.isArray(columns) || !Array.isArray(matrix)) return null;
  return <div className="op-result__table">
    <table>
      <thead><tr><th scope="col">Asset</th>{columns.map((name, i) => <th key={i} scope="col">{formatScalar(name)}</th>)}</tr></thead>
      <tbody>{matrix.map((row, i) => Array.isArray(row) && <tr key={i}>
        <th scope="row">{formatScalar(columns[i])}</th>
        {row.map((cell, j) => <td key={j} data-numeric>{formatScalar(cell)}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

function researchSummary(result: { [key: string]: Json }): Json | null {
  const { operation_id, metrics, mean_baseline, fit, forecast, holdout, split, policy } = result;
  if (typeof operation_id !== "string") return null;
  if (operation_id.startsWith("time_series.local_level") && isRecord(fit) && isRecord(forecast)) {
    return {
      observed_periods: fit.n_observed,
      missing_periods: fit.n_missing,
      forecast_periods: forecast.steps,
      predictive_interval_level: isRecord(policy) ? policy.confidence_level : null,
      interval_basis: operation_id === "time_series.local_level_fit"
        ? "Common scale fitted on the training segment at fixed variance ratios. Intervals are conditional on the fit."
        : "Intervals use the supplied Gaussian variances.",
      holdout_errors: isRecord(holdout) ? holdout.metrics : null,
    };
  }
  if (operation_id.startsWith("prediction.native_") && isRecord(metrics) && isRecord(mean_baseline) && isRecord(split)) {
    return {
      training_rows: split.train_rows,
      test_rows: split.test_rows,
      test_errors: [
        { prediction: "Fitted model", ...metrics },
        { prediction: "Training-mean baseline", rmse: mean_baseline.rmse, mae: mean_baseline.mae, r2: mean_baseline.r2 },
      ],
    };
  }
  if ((operation_id === "quant.replay" || operation_id === "quant.rolling_risk") && isRecord(metrics)) return metrics;
  return null;
}

export function ResultValue({ value }: { value: unknown }) {
  const json = value as Json;
  // A saved result is an envelope: the result, plus where it came from
  // (source, request, fingerprints). The result comes first.
  const envelope = isRecord(json) && isRecord(json.result) ? json : null;
  const local = envelope?.local_detail;
  const result = envelope ? envelope.result : json;
  const headline = isRecord(result) ? researchSummary(result) : null;
  const provenance = envelope ? Object.fromEntries(Object.entries(envelope).filter(([key]) => key !== "result" && key !== "local_detail")) : null;
  return (
    <div className="op-result" aria-label="Analysis result">
      <Value value={headline ?? result} depth={0} />
      {local && isRecord(local) && <LocalDetail value={local} />}
      {headline && <DeferredDetails title="Method and full results">{() => <Value value={result} depth={0} />}</DeferredDetails>}
      {provenance && Object.keys(provenance).length > 0 && (
        <details className="op-result__raw">
          <summary>Provenance</summary>
          <Value value={provenance} depth={1} />
        </details>
      )}
      <details className="op-result__raw">
        <summary>Exact JSON</summary>
        <pre>{JSON.stringify(value, null, 2)}</pre>
      </details>
    </div>
  );
}
