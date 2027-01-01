// v1.9.0 — the slopes at a glance: each estimate (dot) with its confidence
// interval (bar) against zero, so whether an interval crosses zero reads
// without the table. The key term is in the accent colour; an interval that
// crosses zero is drawn muted. Axis ticks and each estimate are labelled.
// Drawn in SVG so positions are attributes, not inline styles.

import { formatEstimate } from "../../format/numbers";
import type { CoefficientRow } from "./resultModel";

const WIDTH = 380;
const ROW = 24;
const VALUE = 64;
const LABEL_GAP = 14;
const LABEL_CHARACTER = 7;
const LABEL_LIMIT = 16;
const AXIS = 22;

/** A label shortened to what its column holds. */
export function shortLabel(label: string): string {
  return label.length > LABEL_LIMIT ? `${label.slice(0, LABEL_LIMIT - 1).trimEnd()}…` : label;
}

/** Two to six round tick values covering [lo, hi]. */
export function niceTicks(lo: number, hi: number): number[] {
  const span = hi - lo || Math.abs(hi) || 1;
  const raw = span / 4;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((candidate) => span / candidate <= 6) ?? 10 * magnitude;
  if (!Number.isFinite(step) || step <= 0) return [...new Set([lo, hi])].filter(Number.isFinite);
  const ticks: number[] = [];
  const first = Math.ceil(lo / step);
  for (let i = 0; i <= 6; i++) {
    const value = (first + i) * step;
    if (!Number.isFinite(value) || value > hi + step * 1e-9 || value === ticks[ticks.length - 1]) break;
    ticks.push(Math.abs(value) < step * 1e-9 ? 0 : value);
  }
  return ticks;
}

export function IntervalPlot({ rows, highlight, levelText }: { rows: CoefficientRow[]; highlight: string; levelText: string }) {
  const drawable = rows.filter((row) => row.estimate !== null).slice(0, 8);
  if (drawable.length === 0) return null;
  const reported = drawable.filter((row) => row.ciLow !== null && row.ciHigh !== null);
  const caption = reported.length === 0 ? "Estimates · intervals unavailable"
    : reported.length < drawable.length ? `Estimates with ${levelText} where available` : `Estimates with ${levelText}`;
  const description = (row: CoefficientRow) => row.ciLow === null || row.ciHigh === null ? "Interval unavailable"
    : `${levelText} ${formatEstimate(row.ciLow)} to ${formatEstimate(row.ciHigh)}`;
  const values = [...drawable.map((row) => row.estimate!), ...reported.flatMap((row) => [row.ciLow!, row.ciHigh!]), 0];
  const magnitude = Math.max(...values.map(Math.abs)) || 1;
  const unit = Number.isFinite(2 * magnitude) && magnitude / 100 > 0 ? 1 : magnitude;
  const min = Math.min(...values) / unit;
  const max = Math.max(...values) / unit;
  const pad = (max - min || 1) * 0.06;
  const lo = min - pad;
  const hi = max + pad;
  const labelWidth = Math.max(...drawable.map((row) => shortLabel(row.label).length)) * LABEL_CHARACTER + LABEL_GAP;
  const plotWidth = WIDTH - labelWidth - VALUE - 8;
  const x = (value: number) => labelWidth + ((value / unit - lo) / (hi - lo)) * plotWidth;
  const shortNumber = (value: number) => Math.abs(value) >= 1e7 ? value.toExponential(2) : formatEstimate(value);
  const top = drawable.length * ROW + 4;
  const height = top + AXIS;
  const ticks = [...new Set(niceTicks(lo, hi).map((tick) => tick * unit).filter(Number.isFinite))];

  return (
    <figure className="ws-interval">
      <figcaption className="ws-interval__caption">{caption}</figcaption>
      <svg
        viewBox={`0 0 ${WIDTH} ${height}`}
        width={WIDTH}
        height={height}
        role="img"
        aria-label={`${caption} · ${drawable
          .map((row) => `${row.label} ${formatEstimate(row.estimate)} (${description(row)})`)
          .join(", ")}`}
      >
        {ticks.map((tick) => (
          <g key={tick}>
            <line x1={x(tick)} x2={x(tick)} y1={2} y2={top} className={tick === 0 ? "ws-interval__zero" : "ws-interval__grid"} />
            <text x={x(tick)} y={height - 6} textAnchor="middle" className="ws-interval__tick">
              {shortNumber(tick)}
            </text>
          </g>
        ))}
        {drawable.map((row, index) => {
          const y = index * ROW + 14;
          const crossesZero = row.ciLow !== null && row.ciHigh !== null && row.ciLow <= 0 && row.ciHigh >= 0;
          const className = ["ws-interval__row", row.term === highlight && "ws-interval__row--key", crossesZero && "ws-interval__row--null"]
            .filter(Boolean)
            .join(" ");
          return (
            <g key={row.term} className={className}>
              <title>
                {`${row.label}: ${formatEstimate(row.estimate)}, ${description(row)}${crossesZero ? " (crosses zero)" : ""}`}
              </title>
              <text x={labelWidth - 10} y={y + 4} textAnchor="end" className="ws-interval__label">
                {shortLabel(row.label)}
              </text>
              {row.ciLow !== null && row.ciHigh !== null && (
                <line x1={x(row.ciLow)} x2={x(row.ciHigh)} y1={y} y2={y} className="ws-interval__bar" />
              )}
              <circle cx={x(row.estimate!)} cy={y} r={4} className="ws-interval__dot" />
              <text x={WIDTH - 4} y={y + 4} textAnchor="end" className="ws-interval__value">
                {shortNumber(row.estimate!)}
              </text>
            </g>
          );
        })}
      </svg>
    </figure>
  );
}
