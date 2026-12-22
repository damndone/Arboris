import { InfoHint } from "../theme/InfoHint";
import type { Capabilities } from "../capabilities/types";

export function ImputationControls(props: {
  capabilities: Capabilities | null | undefined;
  value: string | null; // method key or null (not requested)
  onChange: (key: string | null) => void;
}) {
  const methods = props.capabilities?.imputation_methods ?? [];
  if (methods.length === 0) return null;

  if (methods.length === 1) {
    const only = methods[0];
    const isMice = only.key.toLowerCase() === "mice";
    return (
      <div className="imputation-controls">
        <label className="imputation-controls__row">
          <input
            className="imputation-controls__toggle"
            type="checkbox"
            checked={props.value === only.key}
            onChange={(e) => props.onChange(e.target.checked ? only.key : null)}
          />
          <span>Impute missing values ({only.label})</span>
        </label>
        {(only.description || isMice) && (
          <InfoHint label={`About ${only.label}`}>
            {only.description}
            {only.description && isMice ? " " : null}
            {isMice &&
              "MICE estimates plausible numeric values from relationships among the observed columns so fewer rows are discarded. Consider it when roughly more than 5–10% of rows would otherwise be dropped and at least two useful numeric variables remain. Leave it off for minor missingness or when you prefer complete-case analysis."}
          </InfoHint>
        )}
      </div>
    );
  }

  // 2+ methods: select
  return (
    <div className="imputation-controls">
      <label>
        Imputation
        <select
          value={props.value ?? ""}
          onChange={(e) => props.onChange(e.target.value || null)}
        >
          <option value="">(none)</option>
          {methods.map((m) => (
            <option key={m.key} value={m.key} title={m.description}>
              {m.label}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
