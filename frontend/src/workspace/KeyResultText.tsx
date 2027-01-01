import { formatEstimate, formatInterval, formatPValue } from "../format/numbers";
import type { RunOverview } from "./runOverview";
import "./keyResult.css";

/** One saved coefficient on one line: name, estimate, interval, p-value. */
export function KeyResultText({ result }: { result: NonNullable<RunOverview["result"]> }) {
  return (
    <span className="key-result">
      <span className="key-result__label" title={result.label}>{result.label}</span>
      <strong>{formatEstimate(result.estimate)}</strong>
      {result.lower !== null && result.upper !== null && <span>{formatInterval(result.lower, result.upper)}</span>}
      {result.p !== null && <span>p {result.p < 0.001 ? formatPValue(result.p) : `= ${formatPValue(result.p)}`}</span>}
    </span>
  );
}
