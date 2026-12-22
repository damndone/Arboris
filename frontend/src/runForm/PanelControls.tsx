import { InfoHint } from "../theme/InfoHint";
import type { Capabilities } from "../capabilities/types";
import { CovarianceSelect } from "./CovarianceSelect";

const PANEL_COVARIANCE_LABELS: Record<string, string> = {
  clustered: "Clustered by entity (default)",
  robust: "Robust, not clustered",
  unadjusted: "Unadjusted",
};

export function PanelControls(props: {
  capabilities: Capabilities | null | undefined;
  columns: string[];
  entity: string;
  time: string;
  covariance: string;
  onEntity: (v: string) => void;
  onTime: (v: string) => void;
  onCovariance: (v: string) => void;
}) {
  return (
    <div className="ios-group" aria-label="Panel settings">
      <div className="ios-group-label">
        Panel settings — entity or time
        <InfoHint label="About panel settings">Leave both empty and they are detected automatically.</InfoHint>
      </div>
      <div className="ios-row-pair">
        <label className="ios-field">
          <span>Entity column</span>
          <select aria-label="entity" value={props.entity}
            onChange={(e) => props.onEntity(e.target.value)}>
            <option value="">(auto)</option>
            {props.columns.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <label className="ios-field">
          <span>Time column</span>
          <select aria-label="time" value={props.time}
            onChange={(e) => props.onTime(e.target.value)}>
            <option value="">(auto)</option>
            {props.columns.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
      </div>
      <CovarianceSelect capabilities={props.capabilities} modelType="panel_ols" labels={PANEL_COVARIANCE_LABELS}
        value={props.covariance} onChange={props.onCovariance} />
    </div>
  );
}
