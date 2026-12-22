import type { AgentPlan } from "./agentTypes";

type Completion = NonNullable<AgentPlan["completion"]>;
const estimands = ["ATT", "ATC", "ATE"] as const;
export type ResearchTarget = { estimand: (typeof estimands)[number]; outcome: string; treatment: string };

export function researchTargets(completion: Completion | undefined): ResearchTarget[] {
  if (!completion) return [];
  const rows = "targets" in completion && Array.isArray(completion.targets)
    ? completion.targets : completion.target ? [completion.target] : [];
  return rows.filter((row): row is ResearchTarget => row != null
    && estimands.some(estimand => estimand === row.estimand) && typeof row.outcome === "string" && typeof row.treatment === "string");
}

export function targetError(rows: ResearchTarget[]) {
  if (rows.some(row => !row.outcome.trim() || !row.treatment.trim())) return "Enter an outcome and treatment for each target.";
  if (new Set(rows.map(row => JSON.stringify([row.estimand, row.outcome, row.treatment]))).size !== rows.length) {
    return "Each target must have a distinct estimand, outcome or treatment.";
  }
  return null;
}

export function revisedCompletion(completion: Completion, rows: ResearchTarget[]) {
  const revised: Record<string, unknown> = { ...completion };
  delete revised.target;
  delete revised.targets;
  if (rows.length === 1) revised.target = rows[0];
  if (rows.length > 1) revised.targets = rows;
  return revised;
}

export function PlanResearchTargets({ completion, rows, onEdit }: {
  completion: Completion;
  rows: ResearchTarget[];
  onEdit?: (rows: ResearchTarget[]) => void;
}) {
  if (!onEdit && !rows.length) return null;
  const source = completion.source;
  const last = rows[rows.length - 1];
  const error = targetError(rows);
  const update = (index: number, fields: Partial<ResearchTarget>) => {
    onEdit?.(rows.map((row, i) => i === index ? { ...row, ...fields } : row));
  };
  return <section aria-label="Research targets">
    <strong>Research targets</strong>
    {!onEdit && <ul>
      {rows.map(row => <li key={JSON.stringify(row)}>{row.estimand} of {row.treatment} on {row.outcome}</li>)}
    </ul>}
    {source && <details className="wb-agent-plan__detail">
      <summary>Source: {String(source.artifact_id ?? "")}</summary>
      <div>Run: {String(source.run_id ?? "")}</div>
      <div>SHA-256: {String(source.sha256 ?? "")}</div>
    </details>}
    {onEdit && <>
      {rows.map((row, i) => <fieldset key={i}>
        <legend>Target {i + 1}</legend>
        <label>Estimand <select aria-label={`Estimand ${i + 1}`} value={row.estimand}
          onChange={e => {
            const estimand = estimands.find(choice => choice === e.target.value);
            if (estimand) update(i, { estimand });
          }}>
          {estimands.map(choice => <option key={choice}>{choice}</option>)}
        </select></label>
        {(["outcome", "treatment"] as const).map(field => {
          const label = field === "outcome" ? "Outcome" : "Treatment";
          return <label key={field}>{label} <input aria-label={`${label} ${i + 1}`} maxLength={200}
            value={row[field]} onChange={e => update(i, { [field]: e.target.value })}/></label>;
        })}
        <button type="button" aria-label={`Remove target ${i + 1}`} onClick={() => onEdit(rows.filter((_, n) => n !== i))}>Remove</button>
      </fieldset>)}
      <button type="button" disabled={rows.length >= 6}
        onClick={() => onEdit([...rows, { estimand: last?.estimand ?? "ATT", outcome: "", treatment: last?.treatment ?? "" }])}>
        Add target
      </button>
      {error && <p role="alert">{error}</p>}
    </>}
  </section>;
}
