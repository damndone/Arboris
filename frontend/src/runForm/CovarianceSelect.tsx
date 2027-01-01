import type { Capabilities } from "../capabilities/types";

export function covarianceDefault(capabilities: Capabilities | null | undefined, modelType?: string): string {
  // v1.8.11: a family may declare its own default (panel and DID cluster by
  // entity); it is the value of that family's covariance control.
  const family = modelType ? capabilities?.model_types?.find((entry) => entry.key === modelType) : undefined;
  const declared = family?.params?.find((param) => param.key === "covariance")?.value;
  if (typeof declared === "string" && declared) return declared;
  // U3: read the option the backend flags as default. Fall back to the first
  // option only if none is flagged (defensive) — never assume ordering.
  const options = capabilities?.covariance_options ?? [];
  return (options.find((option) => option.default)?.key ?? options[0]?.key) ?? "";
}

export function covarianceChoices(capabilities: Capabilities | null | undefined, modelType?: string,
  labels?: Record<string, string>) {
  const options = capabilities?.covariance_options ?? [];
  const model = capabilities?.model_types?.find((entry) => entry.key === modelType);
  const declared = model?.params?.find((param) => param.key === "covariance")?.options;
  if (!declared) return model?.group === "auto" ? options.filter(o => o.key !== "clustered") : options;
  return declared.map(option => {
    const key = typeof option === "string" ? option : String(option.value);
    return { key, label: labels?.[key] ?? (typeof option === "string" ? undefined : option.label) ?? options.find(o => o.key === key)?.label ?? key };
  });
}

export function CovarianceSelect({
  capabilities,
  modelType,
  labels,
  value,
  onChange,
}: {
  capabilities: Capabilities | null | undefined;
  modelType?: string;
  labels?: Record<string, string>;
  value: string;
  onChange: (value: string) => void;
}) {
  const options = covarianceChoices(capabilities, modelType, labels);
  if (options.length === 0) return null;
  const selected = value || covarianceDefault(capabilities, modelType);
  const available = options.some(option => option.key === selected);
  return (
    <label className="ios-field">
      <span>Covariance</span>
      <select
        aria-label="covariance"
        value={available ? selected : ""}
        onChange={(event) => onChange(event.target.value)}
      >
        {!available && <option value="" disabled>Choose covariance</option>}
        {options.map((option) => (
          <option key={option.key} value={option.key}>
            {option.label}
          </option>
        ))}
      </select>
    </label>
  );
}
