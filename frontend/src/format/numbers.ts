/**
 * The one rule for showing a statistic.
 *
 * The same rule the Agent follows when it quotes a number: about four
 * significant digits, a large number keeps its integer digits, and a p-value
 * below 0.001 is written as such rather than as 0. Before v1.8.10 each view had
 * its own `fmt`; the report's regression table printed 0.9928945017762245 and
 * "p = 0".
 */

const MISSING = "—";

function finite(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function formatEstimate(value: number | null | undefined): string {
  if (!finite(value)) return MISSING;
  if (value === 0) return "0";
  const magnitude = Math.abs(value);
  if (magnitude >= 1000) {
    return value.toLocaleString("en-US", { maximumFractionDigits: 0 });
  }
  if (magnitude < 1e-4) {
    const [mantissa, exponent] = value.toExponential(2).split("e");
    return `${Number(mantissa)}e${Number(exponent)}`;
  }
  return String(Number(value.toPrecision(4)));
}

export function formatCount(value: number | null | undefined): string {
  return finite(value) ? value.toLocaleString("en-US", { maximumFractionDigits: 0 }) : MISSING;
}

const COUNT_IN_TEXT = /(?<![\w.,-])\d{4,}(?= (?:rows|units|cols|columns|observations)\b)|(?<=\bn ?= ?)\d{4,}(?![\d.])/g;

/** Writes the sample counts inside a ready-made line the way formatCount does; names, years and other numbers stay as they are. */
export function groupCounts(text: string): string {
  return text.replace(COUNT_IN_TEXT, (digits) => formatCount(Number(digits)));
}

export function formatPValue(value: number | null | undefined): string {
  if (!finite(value)) return MISSING;
  if (value < 0.001) return "< 0.001";
  return value.toFixed(3);
}

export function formatInterval(
  lower: number | null | undefined,
  upper: number | null | undefined,
): string {
  if (!finite(lower) || !finite(upper) || lower > upper) return MISSING;
  return `[${formatEstimate(lower)}, ${formatEstimate(upper)}]`;
}

export function intervalBounds(pair: unknown): [number, number] | null {
  if (!Array.isArray(pair) || pair.length !== 2) return null;
  const [lower, upper] = pair;
  return finite(lower) && finite(upper) && lower <= upper ? [lower, upper] : null;
}

export function coefficientLimits(row: {ci_lower?: unknown; ci_upper?: unknown; confidence_interval?: unknown}) {
  const fields = "ci_lower" in row || "ci_upper" in row;
  const pair = fields ? intervalBounds([row.ci_lower, row.ci_upper]) : intervalBounds(row.confidence_interval);
  if (fields && row.confidence_interval != null) {
    const other = intervalBounds(row.confidence_interval);
    if (!other || pair?.[0] !== other[0] || pair[1] !== other[1]) return null;
  }
  return pair;
}

export function intervalLabel(model: object, label = "CI", fallback: number | null = .95) {
  const record = model as Record<string, unknown>;
  const levels = [record, record.inference_config, record.covariance_evidence]
    .map((entry) => (entry as {confidence_level?: unknown} | null)?.confidence_level)
    .filter((v) => v != null)
    .map((v) => typeof v === "number" && v > 0 && v !== 1 && v < 100 ? (v > 1 ? v / 100 : v) : NaN);
  const level = levels.length ? levels[0] : fallback;
  return level && levels.every((v) => v === level) ? `${Number((level * 100).toPrecision(12))}% ${label}` : label;
}

export function reportedProbability(row: Record<string, unknown>) {
  const {log_p_value: log, p_value_display: display, p_value: raw} = row;
  const parts = typeof display === 'string' && /^(\d\.\d{6})e(-\d+)$/.exec(display);
  const matched = typeof log === 'number' && Number.isFinite(log) && Math.exp(log) === (raw ?? 0)
    && (raw === null ? display === '< 5e-324'
      : typeof raw === 'number' && raw > 0 && raw < 2 ** -1022 && parts
        && Math.exp(log - Number(parts[2]) * Math.LN10).toFixed(6) === parts[1]);
  return matched ? display : raw;
}
