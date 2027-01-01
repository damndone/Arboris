import type { DomainMemoryCandidate } from "./domainMemoryContracts";

export interface DomainMemoryReviewQueueProps {
  /** Left out where the page already names this list. */
  heading?: string;
  candidates: DomainMemoryCandidate[];
  onReview: (candidateId: string, decision: "approved" | "rejected", revision: number) => void;
}

export function DomainMemoryReviewQueue({ heading, candidates, onReview }: DomainMemoryReviewQueueProps) {
  return (
    <section className={heading && "nb-context-slice"} data-testid="domain-memory-review-queue" aria-label="Domain memory review queue">
      {heading && (
        <header className="nb-context-header">
          <span className="nb-label">{heading}</span>
          <span>explicit review · no automatic execution</span>
        </header>
      )}
      {candidates.length === 0 ? <p>No pending memory candidates.</p> : (
        <ul>
          {candidates.map((candidate) => (
            <li key={`${candidate.candidate_id}@${candidate.revision}`}>
              <p>{candidate.compact_lesson}</p>
              <small>{`${candidate.memory_kind} · sources ${candidate.source_summary_refs.join(", ")}`}</small>
              {candidate.status === "approved" ? (
                <button type="button" onClick={() => onReview(candidate.candidate_id, "approved", candidate.revision)}>Finish approval</button>
              ) : candidate.status === "needs_review" ? (
                <div>
                  <button type="button" data-testid={`domain-memory-review-approve-${candidate.candidate_id}`} onClick={() => onReview(candidate.candidate_id, "approved", candidate.revision)}>Approve memory</button>
                  <button type="button" data-testid={`domain-memory-review-reject-${candidate.candidate_id}`} onClick={() => onReview(candidate.candidate_id, "rejected", candidate.revision)}>Reject</button>
                </div>
              ) : (
                <div>
                  <small>Awaiting readiness review. It cannot be approved yet.</small>
                  <button type="button" data-testid={`domain-memory-review-reject-${candidate.candidate_id}`} onClick={() => onReview(candidate.candidate_id, "rejected", candidate.revision)}>Discard candidate</button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
