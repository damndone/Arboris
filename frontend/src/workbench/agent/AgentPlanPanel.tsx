import { useEffect, useRef, useState } from "react";
import { PlanResearchTargets, researchTargets, revisedCompletion, targetError, type ResearchTarget } from "./PlanResearchTargets";
import { useAgentSurfaceOptional } from "./AgentSurfaceContext";
import type { AgentPlan, AgentPlanPatch, AgentPlanPreflight, AgentPlanRequirement, AgentProposal } from "./agentTypes";

function slotText(plan: AgentPlan, slot: AgentPlanRequirement["covers"][number]) {
  return "criterion_index" in slot ? plan.criteria[slot.criterion_index]
    : plan.steps.find(step => step.step_id === slot.step_id)?.expected_outputs[slot.output_index];
}

function coveredOperations(step: AgentPlan["steps"][number]): number {
  const counts = new Map<string, number>();
  for (const operation of step.completed_operation_ids ?? []) {
    counts.set(operation, (counts.get(operation) ?? 0) + 1);
  }
  let covered = 0;
  for (const operation of step.operation_ids) {
    const remaining = counts.get(operation) ?? 0;
    if (remaining > 0) {
      counts.set(operation, remaining - 1);
      covered += 1;
    }
  }
  return covered;
}

function StepConfirmationClock({ step, proposals }: {
  step: AgentPlan["steps"][number];
  proposals: AgentProposal[];
}) {
  const ref = step.proposal_ref;
  const confirmation = ref && proposals.find(proposal => proposal.proposal_id === ref.proposal_id
    && proposal.revision === ref.revision && proposal.fingerprint === ref.fingerprint)?.confirmation;
  const start = confirmation && confirmation.revision === ref?.revision && confirmation.fingerprint === ref.fingerprint
    && confirmation.proposal_id === ref.proposal_id ? Date.parse(confirmation.confirmed_at) : NaN;
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!Number.isFinite(start)) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [start]);
  if (!Number.isFinite(start) || now < start) return null;
  return <div className="wb-agent-plan__detail">{Math.floor((now - start) / 1000)} s since confirmation</div>;
}

/** This plan authorizes workflow scope; it is not statistical preregistration. */
const ASKED_RESULTS = { confidence_interval: "Confidence interval", robustness_check: "Robustness check" };

export function AgentPlanPanel() {
  const agent = useAgentSurfaceOptional();
  const [draft, setDraft] = useState<(AgentPlanPatch & { editedTargets?: ResearchTarget[] }) | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [parameterCheck, setParameterCheck] = useState<{
    scope: string;
    result?: AgentPlanPreflight;
    error?: string;
  } | null>(null);
  const summaryRef = useRef<HTMLElement>(null);
  const plan = agent?.plan;
  useEffect(() => { setDraft(null); setFailure(null); }, [agent?.sessionId]);
  useEffect(() => {
    if (!agent?.planViewRequest) return;
    setOpen(true);
    summaryRef.current?.focus();
    summaryRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [agent?.planViewRequest]);
  if (!agent) return null;
  if (!plan) return agent.planError ? <section className="wb-agent-plan" aria-label="Analysis plan"><p role="alert">{agent.planError}</p><button onClick={() => void agent.refreshPlan?.()}>Reload current plan</button></section> : null;
  const busy = agent.planBusy || agent.isSubmitting || agent.sessionStatus === "running";
  const changed = draft !== null && draft.version !== plan.version;
  const operationCoverage = new Map(plan.steps.map(step => [step.step_id, coveredOperations(step)]));
  const verifiedDone = new Set(plan.steps.filter(step => ["done", "completed"].includes(step.status)
    && operationCoverage.get(step.step_id) === step.operation_ids.length).map(step => step.step_id));
  const finishedDraft = plan.status === "draft" && verifiedDone.size > 0
    && plan.steps.every(step => step.status === "skipped" || verifiedDone.has(step.step_id));
  const awaitingApproval = plan.approved_version !== plan.version && !finishedDraft && ["draft","needs_approval"].includes(plan.status);
  const checkScope = JSON.stringify([agent.sessionId, plan.plan_id, plan.version]);
  const check = parameterCheck?.scope === checkScope ? parameterCheck : null;
  const preflight = check?.result;
  const checking = check !== null && !check.result && !check.error;
  const blocked = preflight?.can_approve === false;
  const checkParameters = async () => {
    const pending = { scope: checkScope };
    setParameterCheck(pending);
    try {
      const result = await agent.readPlanPreflight?.();
      if (result?.plan_id !== plan.plan_id || result.plan_version !== plan.version) {
        throw new Error("The plan changed. Reload it and check the current parameters.");
      }
      setParameterCheck(current => current === pending ? { ...pending, result } : current);
    } catch (error) {
      setParameterCheck(current => current === pending ? { ...pending, error: error instanceof Error ? error.message : "Could not check plan parameters." } : current);
    }
  };
  const approve = () => {setFailure(null);void agent.approvePlan?.(plan.version).catch(error => setFailure(error instanceof Error ? error.message : "Could not approve plan."));};
  const verification = agent.planVerification?.plan_id === plan.plan_id && agent.planVerification.plan_version === plan.version
    ? agent.planVerification : null;
  const targets = researchTargets(plan.completion);
  const estimates = new Map(preflight?.steps.map(step => [step.step_id, step.estimated_seconds]));
  // v1.9.1: one line until opened, so the conversation keeps the panel.
  return <details className="wb-agent-plan" aria-label="Analysis plan" open={open || draft !== null || undefined}
    onToggle={event => setOpen((event.currentTarget as HTMLDetailsElement).open)}>
    <summary ref={summaryRef} tabIndex={0}>
      <span className="wb-agent-plan__title">Plan v{plan.version}</span>
      <span className="wb-agent-plan__meta">{finishedDraft ? "completed" : plan.status} · Execution: {verifiedDone.size}/{plan.steps.length} completed {plan.steps.length === 1 ? "step" : "steps"}</span>
      {plan.steps.filter(step => step.status === "running" || step.status === "awaiting").map(step => (
        <span className="wb-agent-plan__meta" key={step.step_id}>{step.status === "running" ? "Running" : "Waiting"}: {step.title}</span>
      ))}
      {blocked && <span className="wb-agent-plan__meta">Parameters blocked</span>}
      {!draft && awaitingApproval && agent.executionMode === "auto"
        && <span className="wb-agent-plan__mode" title="Approved steps run without asking, except high-risk steps and steps a project rule holds.">Auto mode</span>}
      {!draft && awaitingApproval && <button type="button" className="wb-agent-plan__approve" disabled={busy || checking || blocked}
        onClick={event => {event.preventDefault();approve();}}>Approve plan v{plan.version}</button>}
    </summary>
    <p className="wb-agent-plan__note">Approval authorizes this plan version. It does not establish statistical preregistration.</p>
    {draft ? <>
      <label>Question<textarea aria-label="Plan question" maxLength={1000} value={draft.question ?? ""} onChange={e => setDraft({...draft,question:e.target.value})}/></label>
      <label>Criteria (one per line)<textarea aria-label="Plan criteria" value={(draft.criteria ?? []).join("\n")} onChange={e => setDraft({...draft,criteria:e.target.value.split("\n")})}/></label>
    </> : <><p>{plan.question}</p><ul>{plan.criteria.map((criterion, i) => <li key={i}>{criterion}</li>)}</ul></>}
    {plan.completion && <PlanResearchTargets completion={plan.completion} rows={draft?.editedTargets ?? targets}
      onEdit={draft ? editedTargets => setDraft({ ...draft, editedTargets }) : undefined}/>}
    {Boolean(plan.completion?.requirements?.length) && <section aria-label="Fixed deliverable definitions">
      <strong>Machine-checkable definitions</strong>
      <p className="wb-agent-plan__note">Approval fixes these exact requests as the operational meaning of the covered criteria.</p>
      <ul>{plan.completion?.requirements?.map(requirement => <li key={requirement.id}>
        <strong>{requirement.id}</strong>{" · "}{requirement.operation.operation_id}
        <ul>{requirement.covers.map((slot, index) => <li key={index}>{slotText(plan, slot)}</li>)}</ul>
        {Boolean(requirement.delivers?.length) && <p>Delivers: {requirement.delivers?.map(name => ASKED_RESULTS[name as keyof typeof ASKED_RESULTS]).join(", ")}</p>}
        <details><summary>Exact specification · {requirement.operation.step_id}</summary>
          <pre className="wb-agent-plan__spec">{JSON.stringify(requirement.operation.spec, null, 2)}</pre>
        </details>
        {requirement.allow_not_applicable && <small>A producer-verified “not applicable” outcome is permitted.</small>}
      </li>)}</ul>
    </section>}
    <ol>{plan.steps.map(step => <li key={step.step_id} data-status={["done", "completed"].includes(step.status) && !verifiedDone.has(step.step_id) ? "unverified" : step.status}>
      <span className="wb-agent-plan__dot" aria-hidden="true" />
      <div className="wb-agent-plan__step">
        {draft ? <input aria-label={`Step ${step.step_id} title`} maxLength={200} value={draft.steps?.find(s => s.step_id === step.step_id)?.title ?? step.title}
          onChange={e => setDraft({...draft,steps:draft.steps?.map(s => s.step_id === step.step_id ? {...s,title:e.target.value} : s)})}/> : <strong>{step.title}</strong>}
        <div className="wb-agent-plan__detail">
          <span className="wb-agent-plan__status">{step.status}</span>
          {step.depends_on.length > 0 && <> · after {step.depends_on.join(", ")}</>}
          {" · "}{step.operation_ids.join(", ")}
          {step.added_after_results && <> · later plan change</>}
        </div>
        {step.status === "running" && <StepConfirmationClock step={step} proposals={agent.proposals ?? []} />}
        {step.status === "pending" && estimates.get(step.step_id) != null && (
          <div className="wb-agent-plan__detail">Estimated run time: {estimates.get(step.step_id)} s</div>
        )}
        {["done", "completed"].includes(step.status) && !verifiedDone.has(step.step_id) && <p role="note">
          Recorded as done; execution evidence is unavailable. Inspect the original operations before continuing.
        </p>}
        {Boolean(step.completed_operation_ids?.length) && <div className="wb-agent-plan__detail">
          Recorded operations: {operationCoverage.get(step.step_id)}/{step.operation_ids.length}
        </div>}
        {step.expected_outputs.length > 0 && <div className="wb-agent-plan__detail">Expected: {step.expected_outputs.join(", ")}</div>}
      </div>
    </li>)}</ol>
    {agent.readPlanPreflight && <section className="wb-agent-plan__verification" aria-label="Parameter preflight">
      <div className="wb-agent-plan__actions"><strong>Parameter preflight</strong>
        <button type="button" disabled={busy || checking || draft !== null} onClick={() => void checkParameters()}>
          {checking ? "Checking…" : "Check parameters"}
        </button>
      </div>
      <p className="wb-agent-plan__note">Checks this saved plan without running the analysis or calling a model.</p>
      {check?.error && <p role="alert">{check.error}</p>}
      {preflight && <>
        <p role="status">{preflight.status === "ready" ? "Available parameter checks passed"
          : preflight.status === "blocked" ? "Resolve the blocked checks before approval" : "Some checks are deferred"}</p>
        <ul>{preflight.steps.map(step => <li key={step.step_id}>
          <strong>{plan.steps.find(item => item.step_id === step.step_id)?.title ?? step.step_id}</strong>
          {` · ${step.status} · ${step.estimated_seconds == null ? "duration unknown" : `estimated ${step.estimated_seconds} s`}`}
          {step.source && <div className="wb-agent-plan__detail" title={step.source.sha256}>
            {`Source: ${step.source.run_id} · ${step.source.node_ref} · ${step.source.artifact_id}`}
          </div>}
          <ul>{step.checks.map((item, index) => <li key={index}>
            {item.operation_id && <>{item.operation_id} · </>}{item.message}
            {Boolean(item.columns?.length || item.parameter_fields?.length) && <div className="wb-agent-plan__detail">
              {[item.columns?.length && `Columns: ${item.columns.join(", ")}`,
                item.parameter_fields?.length && `Fields: ${item.parameter_fields.join(", ")}`].filter(Boolean).join(" · ")}
            </div>}
          </li>)}</ul>
        </li>)}</ul>
      </>}
    </section>}
    <section className="wb-agent-plan__verification" aria-label="Deliverable verification">
      <div className="wb-agent-plan__actions"><strong>Deliverable verification</strong>
        <button type="button" disabled={agent.planBusy || agent.planVerificationBusy}
          onClick={() => void agent.verifyPlan?.()}>{agent.planVerificationBusy ? "Checking…" : "Check deliverables"}</button>
      </div>
      <p className="wb-agent-plan__note">Execution counts use operation receipts. Deliverables can reuse registered artifacts. Results reflect the last check; recheck after operations change. This does not call a model.</p>
      {agent.planVerificationError && <p role="alert">{agent.planVerificationError}</p>}
      {verification ? <>
        <p role="status">{verification.status === "requirements_met" ? "Delivery requirements met" : "Partial completion"}
          {" · "}{verification.playbook_status === "requirements_met" ? "Core analysis checks met" : "Core analysis checks incomplete"}</p>
        <ul>{verification.criteria_verification.requirements.map(requirement => <li key={requirement.id}>
          <strong>{requirement.id || "Plan definitions"} · {requirement.status}</strong>
          <p>{requirement.reason}</p>
          {requirement.delivers?.map(item => <p key={item.result}>{ASKED_RESULTS[item.result]}: {item.status}</p>)}
          {requirement.verified_artifacts.length > 0 && <small>{requirement.verified_artifacts.length} registered artifact{requirement.verified_artifacts.length === 1 ? "" : "s"}</small>}
        </li>)}
          {verification.criteria_verification.unbound_slots.map((slot, index) => <li key={`unbound-${index}`}>
            Not bound: {slotText(plan, slot)}
          </li>)}
        </ul>
      </> : !agent.planVerificationError && <p className="wb-agent-plan__note" role="status">Not checked for this plan version.</p>}
    </section>
    {changed && <p role="status">A newer plan is available. Your draft is kept; discard it to edit the current version.</p>}
    {(failure || agent.planError) && <p role="alert">{failure ?? agent.planError}{draft ? " Your draft is kept." : ""} Reload the current plan to review changes.</p>}
    <div className="wb-agent-plan__actions">
      {draft ? <>
        <button disabled={busy || changed || Boolean(draft.editedTargets && targetError(draft.editedTargets))} onClick={() => {
          setFailure(null);
          const submittedDraft = draft;
          const { editedTargets, ...patch } = submittedDraft;
          if (editedTargets && plan.completion) patch.completion = revisedCompletion(plan.completion, editedTargets);
          void agent.savePlan?.({...patch,criteria:patch.criteria?.filter(criterion => criterion.trim())})
            .then(() => setDraft(current => current === submittedDraft ? null : current))
            .catch(error => setFailure(error instanceof Error ? error.message : "Could not save plan."));
        }}>Save plan</button>
        <button disabled={busy} onClick={() => {setDraft(null);setFailure(null);}}>Discard draft</button>
      </> : <>
        <button disabled={busy} onClick={() => setDraft({version:plan.version,question:plan.question,criteria:[...plan.criteria],steps:plan.steps.map(s => ({step_id:s.step_id,title:s.title,operation_ids:[...s.operation_ids],depends_on:[...s.depends_on],expected_outputs:[...s.expected_outputs]}))})}>Edit plan</button>
        {agent.executionMode === "auto" && agent.approveAndRunPlan && awaitingApproval && <>
          <button disabled={busy || checking || blocked || Boolean(agent.durableTurns?.length)} onClick={() => {
            setFailure(null);
            void agent.approveAndRunPlan?.(plan.version).catch(error => setFailure(error instanceof Error ? error.message : "Could not approve and run plan."));
          }}>Approve and run plan v{plan.version}</button>
          <small>Approve and run starts a model request.</small>
        </>}
      </>}
      <button disabled={agent.planBusy} onClick={() => void agent.refreshPlan?.()}>Reload current plan</button>
    </div>
    {agent.planVersions && agent.planVersions.length > 1 && <details><summary>Plan versions</summary><ul>{agent.planVersions.map((v, index) => <li key={`${v.version}:${index}`}>v{v.version} · {v.status} · {v.updated_at}</li>)}</ul></details>}
  </details>;
}
