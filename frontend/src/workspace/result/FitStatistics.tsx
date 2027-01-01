import {formatEstimate, formatPValue} from "../../format/numbers";
import type {FitStat} from "./resultModel";
import "./modelResult.css";

export function FitStatistics({stats, reason}: {stats: FitStat[]; reason?: unknown}) {
  const note = typeof reason === "string" && reason ? <p>{reason}</p> : null;
  if (!stats.length) return note;
  return (<>
    <dl className="ws-result__stats" aria-label="Fit statistics">
      {stats.map(({label, value}) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd title={String(value)}>{label === "n" ? value.toLocaleString("en-US") :
            label === "LR p-value" ? formatPValue(value) :
            label.endsWith("(log likelihood)") ? value.toLocaleString("en-US", {maximumFractionDigits: 6}) : formatEstimate(value)}</dd>
        </div>
      ))}
    </dl>
    {note}
  </>);
}
