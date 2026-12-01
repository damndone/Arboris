import { useDraftActions } from "../../lineage/drafts/DraftActionsContext";
import type { AgentProposal } from "./agentTypes";

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function columns(value: unknown): string {
  if (Array.isArray(value) && value.every(item => typeof item === "string")) return value.join(", ") || "None";
  return typeof value === "string" && value ? value : "Unspecified";
}

export function IVProposalSummary({ proposal }: { proposal: AgentProposal }) {
  const registry = useDraftActions()?.registry;
  const runSource = [proposal.target.run_id, proposal.target.artifact_id].filter(Boolean).join(" / ");
  const params = record(proposal.changes.model_params);
  if (proposal.operation_id === "model.genesis" && params.model_type === "iv_2sls") {
    const id = proposal.target.dataset_source_id;
    const pin = record(proposal.preconditions.genesis_draft);
    const entry = typeof id === "string" && id === pin.draft_id ? registry?.get(id) : null;
    const upload = entry && entry.draftHash === pin.draft_hash
      ? entry.draft?.graph.nodes.find(node => node.node_type === "input.upload") : null;
    const source = upload?.node_type === "input.upload" ? upload.upload.filename : id;
    return <IVFields title="Uploaded IV specification" source={source} outcome={params.y} endogenous={params.iv_endog}
      instruments={params.iv_instruments} controls={params.x} covariance={params.covariance} />;
  }
  const steps = proposal.operation_id === "operation.multi_step" ? proposal.changes.steps
    : [{ operation_id: proposal.operation_id, spec: proposal.changes }];
  if (!Array.isArray(steps)) return null;
  return <>{steps.map((value, i) => {
    const step = record(value);
    const spec = record(step.spec);
    if (step.operation_id !== "model.genesis" || spec.model_family !== "iv_2sls" || !Array.isArray(spec.branches)) return null;
    return spec.branches.map((item, j) => {
      const branch = record(item);
      return <IVFields key={i + ":" + j} title={`IV specification · ${columns(branch.branch_id)}`}
        source={runSource} outcome={branch.outcome} endogenous={branch.iv_endog ?? spec.iv_endog}
        instruments={branch.iv_instruments ?? spec.iv_instruments} controls={branch.predictors} covariance={branch.covariance} />;
    });
  })}</>;
}

function IVFields(props: { title: string; source: unknown; outcome: unknown; endogenous: unknown;
  instruments: unknown; controls: unknown; covariance: unknown }) {
  const fields = [
    ["Source", props.source], ["Outcome (y)", props.outcome], ["Endogenous", props.endogenous],
    ["Excluded instruments", props.instruments], ["Exogenous controls", props.controls], ["Covariance", props.covariance],
  ] as const;
  return <dl aria-label={props.title} className="wb-agent-iv-spec">{fields.map(([label, field]) =>
    <div key={label}><dt>{label}</dt><dd>{columns(field)}</dd></div>)}</dl>;
}
