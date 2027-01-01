// v1.9.1 — a decided proposal, in the conversation where it happened: one line
// ("✓ Approved · Assemble the completed steps into a report · 16:39"); its steps
// and operation open on request.

import type { AgentProposal } from "./agentTypes";
import type { AgentOperationStatus } from "./agentSurfaceHelpers";
import { AgentOperationResult, resultLabel } from "./AgentOperationResult";
import { proposalOutcome, proposalTitle } from "./proposalText";

function clock(at: string): string {
  const time = new Date(at);
  return Number.isNaN(time.getTime()) ? "" : time.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

interface AgentProposalReceiptProps {
  proposal: AgentProposal;
  operation: AgentOperationStatus | null;
  failure?: string;
  onFix?: () => void;
}

export function AgentProposalReceipt({ proposal, operation, failure, onFix }: AgentProposalReceiptProps) {
  const { mark, verb } = proposalOutcome(proposal.status, failure !== undefined);
  const steps = proposal.readable ?? [];
  const receipt = (
    <details className="wb-agent-receipt" data-testid={`agent-proposal-${proposal.proposal_id}`} data-status={failure === undefined ? proposal.status : "failed"}>
      <summary>
        <span className="wb-agent-receipt__mark" aria-hidden="true">{mark}</span>
        <span className="wb-agent-receipt__verb">{verb}</span>
        <span className="wb-agent-receipt__title">{proposalTitle(proposal)}</span>
        {operation && resultLabel(operation) && <span className="wb-agent-receipt__result">Results</span>}
        <span className="wb-agent-receipt__time">{clock(proposal.created_at)}</span>
      </summary>
      {steps.length > 1 && <ol>{steps.map((line, index) => <li key={index}>{line}</li>)}</ol>}
      <p>{proposal.operation_id} · revision {proposal.revision} · {proposal.status}</p>
      {operation && <AgentOperationResult operation={operation} attached />}
    </details>
  );
  if (failure === undefined) return receipt;
  return (
    <div className="wb-agent-receipt-failure">
      {receipt}
      <p>{failure}</p>
      {onFix && <button type="button" className="wb-agent-message-link" onClick={onFix}>Fix this</button>}
    </div>
  );
}

/** Each decided proposal goes with the turn whose message came last before it;
 *  one that no turn can hold (no dated message yet) is listed under "" at the end. */
export function receiptsByTurn<T extends { id: string; user: { at?: string | null } | null }>(
  turns: T[],
  proposals: AgentProposal[],
): Map<string, AgentProposal[]> {
  const byTurn = new Map<string, AgentProposal[]>();
  const starts = turns.map((turn) => (turn.user?.at ? Date.parse(turn.user.at) : Number.NaN));
  for (const proposal of proposals) {
    const at = Date.parse(proposal.created_at);
    let chosen = -1;
    starts.forEach((start, index) => { if (!Number.isNaN(start) && start <= at) chosen = index; });
    if (chosen < 0) chosen = starts.findIndex((start) => !Number.isNaN(start));
    const id = chosen < 0 ? "" : turns[chosen].id;
    byTurn.set(id, [...(byTurn.get(id) ?? []), proposal]);
  }
  return byTurn;
}
