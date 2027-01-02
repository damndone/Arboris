import type { ResolveNodeOperationContextResult } from "../api/nodeOperationContext";

type FailureResult = Exclude<ResolveNodeOperationContextResult, { ok: true }>;

export function ResolverFailureState({ result, compact = false }: { result: FailureResult; compact?: boolean }) {
  const runs = result.candidate_run_refs?.map((ref) => ref.run_id) ?? [];
  if (compact) {
    return (
      <span data-testid="resolver-failure-state" role="status" title={[result.reason, ...runs].join("\n")}>
        {runs.length > 1 ? `Shared by ${runs.length} versions` : "Version not resolved"}
      </span>
    );
  }
  return (
    <div
      data-testid="resolver-failure-state"
      role="status"
      style={{
        fontSize: "var(--text-small)",
        color: "var(--label-secondary)",
        lineHeight: 1.4,
      }}
    >
      <strong>Node context needs clarification</strong>
      <div>{result.reason}</div>
      {result.candidate_run_refs && result.candidate_run_refs.length > 0 && (
        <div>
          Candidate runs:{" "}
          {result.candidate_run_refs.map((ref) => ref.run_id).join(", ")}
        </div>
      )}
    </div>
  );
}
