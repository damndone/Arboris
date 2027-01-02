import { formatEstimate, formatPValue, reportedProbability } from "../format/numbers";
import { fittedLabel } from "../format/terms";
import type { ModelResult } from "../api";
import "./regressionTable.css";

type EvidenceRecord = Record<string, unknown>;

/**
 * The HTTP model-result envelope is intentionally additive.  `ModelResult`
 * keeps the old generic coefficient contract, while this local view type
 * reads the family fields that are already persisted in the JSON packet.
 */
export type FamilyModelResult = ModelResult & {
  [key: string]: unknown;
};

export type FamilyEvidenceArtifacts = Readonly<Record<string, unknown>>;

const tableStyle = { fontSize: "var(--text-small)", borderCollapse: "collapse" as const };
const cellStyle = { padding: "2px 10px 2px 0", textAlign: "left" as const };

function asRecord(value: unknown): EvidenceRecord | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as EvidenceRecord
    : null;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function asStringArray(value: unknown): string[] {
  return asArray(value).filter((item): item is string => typeof item === "string");
}

function asRecordEntries(value: unknown): Array<[string, EvidenceRecord]> {
  const record = asRecord(value);
  if (!record) return [];
  return Object.entries(record).flatMap(([key, item]) => {
    const child = asRecord(item);
    return child ? [[key, child] as [string, EvidenceRecord]] : [];
  });
}

function asValueEntries(value: unknown): Array<[string, unknown]> {
  const record = asRecord(value);
  return record ? Object.entries(record) : [];
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "—";
  if (typeof value === "string" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return "—";
  }
}

function compactNumber(value: unknown): string {
  return typeof value === "number" ? formatEstimate(value) : displayValue(value);
}

function displayInterval(value: unknown, render = displayValue): string {
  const record = asRecord(value);
  if (record) {
    return `[${render(record.ci_lower)}, ${render(record.ci_upper)}]`;
  }
  if (Array.isArray(value) && value.length >= 2) {
    return `[${render(value[0])}, ${render(value[1])}]`;
  }
  return "—";
}

function artifactPayload(value: unknown): EvidenceRecord | null {
  const record = asRecord(value);
  if (!record) return null;
  const payload = asRecord(record.payload);
  return payload ?? record;
}

function EvidenceSection({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section aria-label={title} style={{ marginTop: 10, overflowX: "auto" }}>
      <h4 style={{ fontSize: "var(--text-small)", margin: "0 0 5px" }}>{title}</h4>
      {children}
    </section>
  );
}

function Unavailable({ label }: { label: string }) {
  return (
    <p style={{ fontSize: "var(--text-small)", color: "var(--label-tertiary)", margin: 0 }}>
      {label} unavailable; no value was supplied by the typed result packet.
    </p>
  );
}

function KeyValueList({ values }: { values: Readonly<Record<string, unknown>> }) {
  return (
    <dl style={{ display: "grid", gridTemplateColumns: "max-content 1fr", gap: "2px 12px", margin: 0, fontSize: "var(--text-small)" }}>
      {Object.entries(values).map(([key, value]) => (
        <div key={key} style={{ display: "contents" }}>
          <dt>{key}</dt>
          <dd style={{ margin: 0 }}>{displayValue(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function OrdinalEvidence({
  model,
  artifacts,
}: {
  model: FamilyModelResult;
  artifacts: FamilyEvidenceArtifacts;
}) {
  const oddsRatios = asRecordEntries(model.odds_ratios);
  const marginalEffects = asArray(model.marginal_effects);
  const probabilities = asArray(model.predicted_probabilities);
  const diagnostic = artifactPayload(artifacts.diagnostics_ordinal_logit_1);
  const parallelLines = asRecord(diagnostic?.parallel_lines);
  const outcomeLevels = asStringArray(model.outcome_levels);

  return (
    <>
      {model.coefficient_scale !== "ordered_probit" && <EvidenceSection title="Odds ratios">
        {oddsRatios.length === 0 ? <Unavailable label="Odds ratios" /> : (
          <table style={tableStyle}>
            <thead><tr><th style={cellStyle}>Variable</th><th style={cellStyle}>OR</th><th style={cellStyle}>95% CI</th></tr></thead>
            <tbody>{oddsRatios.map(([term, values]) => (
              <tr key={term}>
                <td style={cellStyle}>{term}</td>
                <td style={cellStyle}>{displayValue(values.odds_ratio)}</td>
                <td style={cellStyle}>{displayInterval(values)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </EvidenceSection>}
      <EvidenceSection title="Marginal effects">
        {marginalEffects.length === 0 ? <Unavailable label="Marginal effects" /> : (
          <table style={tableStyle}>
            <thead><tr><th style={cellStyle}>Variable</th><th style={cellStyle}>Outcome</th><th style={cellStyle}>Effect</th></tr></thead>
            <tbody>{marginalEffects.flatMap((item, index) => {
              const row = asRecord(item);
              const effects = asRecord(row?.average_effect_by_category);
              return effects
                ? Object.entries(effects).map(([category, effect]) => (
                  <tr key={`${index}-${category}`}>
                    <td style={cellStyle}>{displayValue(row?.variable)}</td>
                    <td style={cellStyle}>{category}</td>
                    <td style={cellStyle}>{displayValue(effect)}</td>
                  </tr>
                ))
                : [];
            })}</tbody>
          </table>
        )}
      </EvidenceSection>
      <EvidenceSection title="Predicted probabilities">
        {probabilities.length === 0 ? <Unavailable label="Predicted probabilities" /> : (
          <table style={tableStyle}>
            <thead><tr><th style={cellStyle}>Row</th>{outcomeLevels.map((level) => <th key={level} style={cellStyle}>{level}</th>)}</tr></thead>
            <tbody>{probabilities.map((item, index) => {
              const row = asRecord(item);
              const values = asRecord(row?.probabilities);
              return (
                <tr key={String(row?.row ?? index)}>
                  <td style={cellStyle}>{displayValue(row?.row ?? index)}</td>
                  {outcomeLevels.map((level) => <td key={level} style={cellStyle}>{displayValue(values?.[level])}</td>)}
                </tr>
              );
            })}</tbody>
          </table>
        )}
      </EvidenceSection>
      <EvidenceSection title="Parallel-lines evidence">
        {!parallelLines ? <Unavailable label="Parallel-lines evidence" /> : (
          <>
            <KeyValueList values={{
              status: parallelLines.status,
              method: parallelLines.method,
              comparisons: asArray(parallelLines.comparisons).length,
            }} />
            {asValueEntries(parallelLines.slope_ranges).length > 0 && (
              <table style={tableStyle}>
                <thead><tr><th style={cellStyle}>Variable</th><th style={cellStyle}>Slope range</th></tr></thead>
                <tbody>{asValueEntries(parallelLines.slope_ranges).map(([term, value]) => (
                  <tr key={term}><td style={cellStyle}>{term}</td><td style={cellStyle}>{displayValue(value)}</td></tr>
                ))}</tbody>
              </table>
            )}
          </>
        )}
      </EvidenceSection>
    </>
  );
}

function MultinomialEvidence({ model }: { model: FamilyModelResult }) {
  const rrr = asRecordEntries(model.relative_risk_ratios);
  const probabilities = asValueEntries(model.predicted_probabilities);
  const marginalEffects = asArray(model.marginal_effects);
  const baseCategory = typeof model.base_category === "string" ? model.base_category : null;
  const hasBaseCategory = baseCategory !== null && baseCategory.trim() !== "";
  return (
    <>
      {hasBaseCategory
        ? <p style={{ margin: "4px 0", fontSize: "var(--text-small)" }}>Base category: <strong>{baseCategory}</strong></p>
        : <Unavailable label="Base category" />}
      <EvidenceSection title="Relative risk ratios">
        {rrr.length === 0 ? <Unavailable label="Relative risk ratios" /> : (
          <table style={tableStyle}>
            <thead><tr><th style={cellStyle}>Outcome / term</th><th style={cellStyle}>RRR</th><th style={cellStyle}>95% CI</th></tr></thead>
            <tbody>{rrr.map(([term, values]) => (
              <tr key={term}><td style={cellStyle}>{term}</td><td style={cellStyle}>{displayValue(values.relative_risk_ratio)}</td><td style={cellStyle}>{typeof values.unavailable_reason === "string" ? values.unavailable_reason : displayInterval(values)}</td></tr>
            ))}</tbody>
          </table>
        )}
      </EvidenceSection>
      <EvidenceSection title="Predicted probabilities">
        {probabilities.length === 0 ? <Unavailable label="Predicted probabilities" /> : (
          <table style={tableStyle}>
            <thead><tr><th style={cellStyle}>Outcome</th><th style={cellStyle}>Row</th><th style={cellStyle}>Probability</th></tr></thead>
            <tbody>{probabilities.flatMap(([category, values]) => (
              asArray(values).map((value, index) => (
                <tr key={`${category}-${index}`}><td style={cellStyle}>{category}</td><td style={cellStyle}>{index}</td><td style={cellStyle}>{displayValue(value)}</td></tr>
              ))
            ))}</tbody>
          </table>
        )}
      </EvidenceSection>
      <EvidenceSection title="Marginal effects">
        {marginalEffects.length === 0 ? <Unavailable label="Marginal effects" /> : (
          <table style={tableStyle}>
            <thead><tr><th style={cellStyle}>Variable</th><th style={cellStyle}>Term</th><th style={cellStyle}>Effect</th></tr></thead>
            <tbody>{marginalEffects.flatMap((item, index) => {
              const row = asRecord(item);
              return asValueEntries(row)
                .filter(([key]) => key !== "variable")
                .map(([key, value]) => (
                  <tr key={`${index}-${key}`}><td style={cellStyle}>{displayValue(row?.variable)}</td><td style={cellStyle}>{key}</td><td style={cellStyle}>{displayValue(value)}</td></tr>
                ));
            })}</tbody>
          </table>
        )}
      </EvidenceSection>
    </>
  );
}

function SurvivalEvidence({
  model,
  artifacts,
}: {
  model: FamilyModelResult;
  artifacts: FamilyEvidenceArtifacts;
}) {
  const artifactId = typeof model.survival_evidence_artifact === "string"
    ? model.survival_evidence_artifact
    : "survival_evidence";
  const evidence = artifactPayload(artifacts[artifactId]);
  const hazardRatios = asValueEntries(model.hazard_ratios);
  if (!evidence) {
    return (
      <p style={{ fontSize: "var(--text-small)", color: "var(--label-tertiary)", margin: 0 }}>
        Survival evidence unavailable; generic coefficient table remains available.
      </p>
    );
  }
  const censoring = asRecord(evidence.censoring);
  const timeToEvent = asRecord(evidence.time_to_event) ?? evidence;
  const omissions = (key: string) => {
    const count = evidence[key + "_omitted"];
    return typeof count === "number" && count > 0 ? <p>{count} more in Raw files</p> : null;
  };
  const kaplanMeier = asArray(evidence.kaplan_meier);
  const logRank = asRecord(evidence.log_rank);
  const riskSet = asArray(evidence.risk_set);
  const schoenfeld = asArray(evidence.schoenfeld);
  return (
    <>
      {hazardRatios.length > 0 && (
        <EvidenceSection title="Cox hazard ratios">
          <table style={tableStyle}><thead><tr><th style={cellStyle}>Variable</th><th style={cellStyle}>Hazard ratio</th></tr></thead>
            <tbody>{hazardRatios.map(([term, value]) => <tr key={term}><td style={cellStyle}>{term}</td><td style={cellStyle}>{displayValue(value)}</td></tr>)}</tbody>
          </table>
        </EvidenceSection>
      )}
      <EvidenceSection title="Censoring and time-to-event">
        <p style={{ margin: "0 0 5px", fontSize: "var(--text-small)" }}>
          Events: {displayValue(censoring?.events)} · Censored: {displayValue(censoring?.censored)}
        </p>
        <KeyValueList values={{
          events: censoring?.events,
          censored: censoring?.censored,
          duration: timeToEvent?.duration_column,
          event: timeToEvent?.event_column,
          entry: "entry_column" in timeToEvent ? timeToEvent.entry_column : "See Raw files",
        }} />
      </EvidenceSection>
      <EvidenceSection title="Kaplan-Meier">
        {kaplanMeier.length === 0 ? <Unavailable label="Kaplan-Meier" /> : (
          <table style={tableStyle}><thead><tr><th style={cellStyle}>Group</th><th style={cellStyle}>Time</th><th style={cellStyle}>Survival</th><th style={cellStyle}>At risk</th></tr></thead>
            <tbody>{kaplanMeier.map((item, index) => { const row = asRecord(item); return <tr key={index}><td style={cellStyle}>{displayValue(row?.group)}</td><td style={cellStyle}>{displayValue(row?.time)}</td><td style={cellStyle}>{displayValue(row?.survival)}</td><td style={cellStyle}>{displayValue(row?.n_at_risk)}</td></tr>; })}</tbody>
          </table>
        )}
        {omissions("kaplan_meier")}
      </EvidenceSection>
      <EvidenceSection title="Log-rank">
        {logRank ? <KeyValueList values={{ status: logRank.status, statistic: logRank.statistic, p_value: reportedProbability(logRank), groups: logRank.groups }} /> : <Unavailable label="Log-rank" />}
      </EvidenceSection>
      <EvidenceSection title="Risk set">
        {riskSet.length === 0 ? <Unavailable label="Risk set" /> : (
          <table style={tableStyle}><thead><tr><th style={cellStyle}>Time</th><th style={cellStyle}>At risk</th><th style={cellStyle}>Events</th><th style={cellStyle}>Censored</th></tr></thead>
            <tbody>{riskSet.map((item, index) => { const row = asRecord(item); return <tr key={index}><td style={cellStyle}>{displayValue(row?.time)}</td><td style={cellStyle}>{displayValue(row?.at_risk)}</td><td style={cellStyle}>{displayValue(row?.events)}</td><td style={cellStyle}>{displayValue(row?.censored)}</td></tr>; })}</tbody>
          </table>
        )}
        {omissions("risk_set")}
      </EvidenceSection>
      <EvidenceSection title="Schoenfeld">
        {schoenfeld.length === 0 ? <Unavailable label="Schoenfeld" /> : (
          <table style={tableStyle}><thead><tr><th style={cellStyle}>Variable</th><th style={cellStyle}>Status</th><th style={cellStyle}>Time correlation</th></tr></thead>
            <tbody>{schoenfeld.map((item, index) => { const row = asRecord(item); return <tr key={index}><td style={cellStyle}>{displayValue(row?.variable)}</td><td style={cellStyle}>{displayValue(row?.status)}</td><td style={cellStyle}>{displayValue(row?.time_correlation)}</td></tr>; })}</tbody>
          </table>
        )}
        {omissions("schoenfeld")}
      </EvidenceSection>
    </>
  );
}

function QuantileEvidence({ model }: { model: FamilyModelResult }) {
  const fits = asRecord(model.fits);
  const quantiles = asArray(model.quantiles).length > 0
    ? asArray(model.quantiles)
    : Object.keys(fits ?? {});
  const bootstrap = asRecord(model.bootstrap);
  const successful = asRecord(bootstrap?.successful_repetitions);
  const intervals = asRecord(bootstrap?.intervals);
  const comparisons = asArray(model.cross_quantile_comparisons).map(item => {
    const row = asRecord(item);
    const fit = asRecord(fits?.[String(row?.lower_quantile)]);
    const details = asRecord(asRecord(fit?.comparison_to_next)?.[String(row?.term)]);
    if (!row || !details || details.upper_quantile !== row.upper_quantile) return row;
    return { ...details, ...row } as EvidenceRecord;
  });
  const method = asRecord(fits?.[String(model.reference_quantile)])?.inference_method;
  const paired = comparisons.filter(row => Array.isArray(row?.bootstrap_interval));
  const bootstrapKeys = new Set([...Object.keys(successful ?? {}), ...Object.keys(intervals ?? {})]);
  const comparisonCell = { ...cellStyle, paddingRight: 6 };
  const comparisonHeader = (...statistics: string[]) => (
    <thead><tr>{["Term", "Lower", "Upper", ...statistics].map(label =>
      <th key={label} scope="col" style={comparisonCell}>{label}</th>)}</tr></thead>
  );
  const comparisonTerms = (row: EvidenceRecord | null) => ["term", "lower_quantile", "upper_quantile"].map(key =>
    <td key={key} style={comparisonCell}>{displayValue(row?.[key])}</td>);
  const unavailable = new Set(comparisons.flatMap(row =>
    typeof row?.inference_unavailable_reason === "string" ? [row.inference_unavailable_reason] : []));
  return (
    <>
      <EvidenceSection title="Quantile fits and confidence intervals">
        {typeof method === "string" && <div className="muted">{method}</div>}
        {quantiles.length === 0 ? <Unavailable label="Quantile fits" /> : quantiles.map((quantile) => {
          const key = String(quantile);
          const fit = asRecord((fits ?? {})[key]);
          const coefficients = asRecordEntries(fit?.coefficients);
          return (
            <div key={key} style={{ marginBottom: 7 }}>
              <strong style={{ fontSize: "var(--text-small)" }}>Quantile {key}{key === String(model.reference_quantile) ? " (reference)" : ""}</strong>
              {typeof fit?.inference_unavailable_reason === "string" && <div>{fit.inference_unavailable_reason}</div>}
              {coefficients.length === 0 ? <Unavailable label={`Quantile ${key}`} /> : (
                <table style={tableStyle}><thead><tr><th style={cellStyle}>Term</th><th style={cellStyle}>Estimate</th><th style={cellStyle}>95% CI</th></tr></thead>
                  <tbody>{coefficients.map(([term, values]) => <tr key={term}><td style={cellStyle}>{term}</td><td style={cellStyle} title={displayValue(values.estimate)}>{compactNumber(values.estimate)}</td><td style={cellStyle} title={displayInterval(values)}>{typeof values.interval_unavailable_reason === "string"
                    ? values.interval_unavailable_reason : displayInterval(values, compactNumber)}</td></tr>)}</tbody>
                </table>
              )}
            </div>
          );
        })}
      </EvidenceSection>
      {bootstrap && bootstrap.repetitions !== 0 && <EvidenceSection title="Bootstrap">
        <div className="muted">{displayValue(bootstrap.repetitions)} repetitions · Seed {displayValue(bootstrap.random_state)}</div>
        {Array.from(bootstrapKeys, key => {
          const rows = asValueEntries(intervals?.[key]);
          return <div key={key}>
            <strong>Quantile {key}</strong> · {displayValue(successful?.[key])} of {displayValue(bootstrap.repetitions)} successful
            {rows.length > 0 && <table style={tableStyle}>
              <thead><tr><th style={cellStyle}>Term</th><th style={cellStyle}>95% CI</th></tr></thead>
              <tbody>{rows.map(([term, bounds]) => <tr key={term}>
                <td style={cellStyle}>{term}</td>
                <td style={cellStyle} title={displayInterval(bounds)}>{displayInterval(bounds, compactNumber)}</td>
              </tr>)}</tbody>
            </table>}
          </div>;
        })}
      </EvidenceSection>}
      <EvidenceSection title="Cross-quantile comparisons">
        {comparisons.length === 0 ? <Unavailable label="Cross-quantile comparisons" /> : (
          <table style={tableStyle}>
            {comparisonHeader("Difference", "Std. error", "p-value")}
            <tbody>{comparisons.map((row, index) => (
              <tr key={index}>
                {comparisonTerms(row)}
                {["difference", "std_error", "p_value"].map(key => {
                  const value = row && key === "p_value" ? reportedProbability(row) : row?.[key];
                  return <td key={key} style={comparisonCell} title={displayValue(value)}>
                    {key === "p_value" && typeof value === "number" ? formatPValue(value) : compactNumber(value)}
                  </td>;
                })}
              </tr>
            ))}</tbody>
          </table>
        )}
        {Array.from(unavailable, reason => <div key={reason}>{reason}</div>)}
      </EvidenceSection>
      {paired.length > 0 && <EvidenceSection title="Paired bootstrap differences">
        <table style={tableStyle}>
          {comparisonHeader("Std. error", "95% CI")}
          <tbody>{paired.map((row, index) => <tr key={index}>
            {comparisonTerms(row)}
            <td style={comparisonCell} title={displayValue(row?.bootstrap_std_error)}>{compactNumber(row?.bootstrap_std_error)}</td>
            <td style={comparisonCell} title={displayInterval(row?.bootstrap_interval)}>{displayInterval(row?.bootstrap_interval, compactNumber)}</td>
          </tr>)}</tbody>
        </table>
      </EvidenceSection>}
    </>
  );
}

function familyTitle(modelType: string): string {
  return {
    ordinal_logit: "Ordered logit",
    multinomial_logit: "Multinomial logit",
    survival_cox: "Survival / Cox",
    quantile_regression: "Quantile regression",
  }[modelType] ?? modelType;
}

function CenteredIntercepts({ model }: { model: FamilyModelResult }) {
  const origins = asValueEntries(model.linear_origins);
  if (!origins.length) return null;
  const fits = asRecordEntries(model.fits);
  const sources: Array<[string, EvidenceRecord]> = fits.length ? fits : [["", model]];
  const rows = sources.flatMap(([key, fit]) => asRecordEntries(fit.coefficients).flatMap(([term, row]) =>
    typeof row.centered_intercept === "number"
      ? [{ label: key ? `${key} · ${term}` : term, value: row.centered_intercept }] : []));
  if (!rows.length) return null;
  return (
    <details className="regression__origins">
      <summary>Centered intercepts</summary>
      <div>{origins.map(([key, value]) => `${key} − ${displayValue(value)}`).join(", ")}</div>
      <table style={tableStyle}>
        <thead><tr><th style={cellStyle}>Term</th><th style={cellStyle}>Centered intercept</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.label}>
          <td style={cellStyle}>{row.label}</td><td style={cellStyle}>{row.value}</td>
        </tr>)}</tbody>
      </table>
    </details>
  );
}

function FamilyEvidenceCard({
  model,
  artifacts,
}: {
  model: FamilyModelResult;
  artifacts: FamilyEvidenceArtifacts;
}) {
  const modelType = typeof model.model_type === "string" ? model.model_type : "";
  const label = fittedLabel(model) ?? familyTitle(modelType);
  return (
    <section
      aria-label={`${label} evidence`}
      data-testid={`family-evidence-${model.model_id}`}
      style={{ marginBottom: 16 }}
    >
      <h3 style={{ fontSize: "var(--text-body)", margin: "0 0 7px" }}>
        <span title={model.model_id}>{label}</span>
        {!fittedLabel(model) && <span style={{ color: "var(--label-tertiary)", fontWeight: 400 }}> ({model.model_id})</span>}
      </h3>
      <CenteredIntercepts model={model} />
      {modelType === "ordinal_logit" && <OrdinalEvidence model={model} artifacts={artifacts} />}
      {modelType === "multinomial_logit" && <MultinomialEvidence model={model} />}
      {modelType === "survival_cox" && <SurvivalEvidence model={model} artifacts={artifacts} />}
      {modelType === "quantile_regression" && <QuantileEvidence model={model} />}
    </section>
  );
}

const SUPPORTED_FAMILIES = new Set([
  "ordinal_logit",
  "multinomial_logit",
  "survival_cox",
  "quantile_regression",
]);

export function FamilyEvidence({
  modelResults,
  artifacts = {},
  runId,
  summary,
}: {
  runId?: string;
  summary?: EvidenceRecord | null;
  modelResults: readonly FamilyModelResult[];
  artifacts?: FamilyEvidenceArtifacts;
}) {
  const familyModels = modelResults.filter((model) => SUPPORTED_FAMILIES.has(String(model.model_type)));
  if (familyModels.length === 0) return null;
  const ref = asRecord(summary?.evidence_ref);
  const evidenceFor = (model: FamilyModelResult) =>
    runId && ref?.run_id === runId && ref.model_id === model.model_id && summary?.model_id === model.model_id &&
    summary.model_type === model.model_type && typeof ref.artifact_id === "string" &&
    typeof ref.sha256 === "string" && /^[a-f0-9]{64}$/.test(ref.sha256)
      ? { [ref.artifact_id]: summary } : artifacts;
  return (
    <section aria-label="Model family evidence" data-testid="model-family-evidence">
      <div className="ln-section-label" style={{ marginBottom: 6 }}>
        Model family evidence
      </div>
      {familyModels.map((model) => (
        <FamilyEvidenceCard key={model.model_id} model={model} artifacts={evidenceFor(model)} />
      ))}
    </section>
  );
}
