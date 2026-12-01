import type { AgentProposal } from "./agentTypes";

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function columns(value: unknown): string {
  if (Array.isArray(value) && value.every(item => typeof item === "string")) return value.join(", ") || "None";
  return typeof value === "string" && value ? value : "Unspecified";
}

export function IVProposalSummary({ proposal }: { proposal: AgentProposal }) {
  const steps = proposal.operation_id === "operation.multi_step" ? proposal.changes.steps
    : [{ operation_id: proposal.operation_id, spec: proposal.changes }];
  if (!Array.isArray(steps)) return null;
  return <>{steps.map((value, i) => {
    const step = record(value);
    const spec = record(step.spec);
    if (step.operation_id !== "model.genesis" || spec.model_family !== "iv_2sls" || !Array.isArray(spec.branches)) return null;
    return spec.branches.map((item, j) => {
      const branch = record(item);
      const fields = [
        ["Source", [proposal.target.run_id, proposal.target.artifact_id].filter(Boolean).join(" / ")],
        ["Outcome (y)", branch.outcome], ["Endogenous", branch.iv_endog ?? spec.iv_endog],
        ["Excluded instruments", branch.iv_instruments ?? spec.iv_instruments],
        ["Exogenous controls", branch.predictors], ["Covariance", branch.covariance],
      ];
      return <dl key={i + ":" + j} aria-label={`IV specification · ${columns(branch.branch_id)}`}
        className="wb-agent-iv-spec">{fields.map(([label, field]) =>
          <div key={String(label)}><dt>{String(label)}</dt><dd>{columns(field)}</dd></div>)}</dl>;
    });
  })}</>;
}
