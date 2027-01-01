import type {ModelResult} from "../../api";
import {intervalLabel} from "../../format/numbers";
import {effectRatios, omittedTerms, type CoefficientRow} from "./resultModel";
import "./modelResult.css";

function ratioText(values: number[]) {
  for (let precision = 10; precision <= 17; precision++) {
    const display = values.map(value => String(Number(value.toPrecision(precision))));
    if (new Set(display).size === new Set(values).size &&
        display.every((text, i) => text !== "1" || values[i] === 1)) return display;
  }
  return values.map(String);
}

export function CoefficientDetails({model, rows}: {model: ModelResult; rows: CoefficientRow[]}) {
  const ratios = effectRatios(model, rows);
  const omitted = omittedTerms(model);
  return <>
    {omitted.length > 0 && <div className="rs-caution" role="note">Omitted · {omitted.join(", ")}</div>}
    {ratios && <details className="ws-result__effects">
      <summary className="ws-result__heading">{ratios.target} ratios · per unit</summary>
      <div className="ws-result__table-scroll" tabIndex={0} role="region" aria-label={`${ratios.target} ratios`}>
        <table className="ws-result__table">
          <thead><tr><th scope="col">Term</th><th scope="col">Ratio</th><th scope="col">{intervalLabel(model)}</th></tr></thead>
          <tbody>{ratios.effects.map(({term, label, estimate, lower, upper}) => {
            const [value, lo, hi] = ratioText([estimate, lower, upper]);
            return <tr key={term}>
              <th scope="row" title={term}>{label}</th>
              <td title={String(estimate)}>{value}</td>
              <td title={`[${lower}, ${upper}]`}>[{lo}, {hi}]</td>
            </tr>;
          })}</tbody>
        </table>
      </div>
    </details>}
  </>;
}
