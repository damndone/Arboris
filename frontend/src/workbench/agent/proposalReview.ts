import type { AgentOperationRecord, AgentProposal } from "./agentTypes";

export function confirmationBinding(proposal: AgentProposal, activeHead: unknown, fallbackRun: string) {
  const proposalHead = proposal.preconditions.active_head_run_id;
  const activeHeadRunId = typeof proposalHead === "string" && proposalHead
    ? proposalHead
    : typeof activeHead === "string" && activeHead ? activeHead
    : fallbackRun;
  const draftPin = proposal.preconditions.genesis_draft;
  const firstFit = proposal.operation_id === "model.genesis" && draftPin !== null && typeof draftPin === "object"
    && "draft_id" in draftPin && typeof draftPin.draft_id === "string" && draftPin.draft_id === proposal.target.dataset_source_id
    && "draft_hash" in draftPin && typeof draftPin.draft_hash === "string" && draftPin.draft_hash.length > 0;
  return { activeHeadRunId, firstFit };
}

function unverified() {
  throw new Error("Could not verify the proposal response. Check the original conversation before continuing.");
}

export function verifyProposal(result: AgentProposal, sessionId: string, original?: AgentProposal, edited = false) {
  if (result.session_id !== sessionId) unverified();
  if (!original) return;
  if (original.proposal_id !== result.proposal_id || original.operation_id !== result.operation_id
      || (edited ? result.revision <= original.revision
        : result.revision !== original.revision || result.fingerprint !== original.fingerprint)) unverified();
}

export function verifyOperation(record: AgentOperationRecord, proposal: AgentProposal, expectedRecord?: string) {
  if (!record.record_id || (expectedRecord && record.record_id !== expectedRecord)
      || record.operation_id !== proposal.operation_id
      || (record.agent_session_id !== undefined && record.agent_session_id !== proposal.session_id)
      || (record.proposal_id !== undefined && record.proposal_id !== proposal.proposal_id)
      || (record.proposal_revision !== undefined && record.proposal_revision !== proposal.revision)
      || (record.proposal_fingerprint !== undefined && record.proposal_fingerprint !== proposal.fingerprint)) unverified();
}
