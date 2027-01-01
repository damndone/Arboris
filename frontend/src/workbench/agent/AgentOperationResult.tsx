import { memo } from "react";
import { formatPValue } from "../../format/numbers";
import { CALCULATION_LABEL, CalculationNote } from "../../workspace/result/CalculationNote";
import type { AgentOperationStatus } from "./agentSurfaceHelpers";
import type { AgentProposal } from "./agentTypes";

/** Reader-facing names for declared post-estimation operations. An unknown
 * operation falls back to its id rather than being hidden. */
const AGENT_POST_ESTIMATION_LABELS: Record<string, string> = {
  "model.quadratic_stationary_point": "Quadratic stationary point",
  "model.joint_f_test": "Joint F test",
  "model.white_test": "White test",
};

function formatAgentResultValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "—";
    return Number.isInteger(value) ? String(value) : value.toFixed(4);
  }
  if (Array.isArray(value)) return value.map(formatAgentResultValue).join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

const INTERNAL_RESULT_FIELD = /(^|_)(id|ref|schema|version|parent)$|^producer$/;

function isScalar(value: unknown): boolean {
  return value === null || ["string", "number", "boolean"].includes(typeof value);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/** One readable line for a record's fields; identity and provenance stay in the record. */
function resultFacts(record: Record<string, unknown>): string {
  const facts: string[] = [];
  for (const [key, value] of Object.entries(record)) {
    const label = key.replace(/_/g, " ");
    if (INTERNAL_RESULT_FIELD.test(key) || holdsRecords(value)) continue;
    if (/p_value(_corrected)?$/.test(key) && typeof value === "number") facts.push(`${label}: ${formatPValue(value)}`);
    else if (isScalar(value)) facts.push(`${label}: ${formatAgentResultValue(value)}`);
    else if (Array.isArray(value) && value.length && value.every(isScalar)) facts.push(`${label}: ${formatAgentResultValue(value)}`);
    else if (isRecord(value)) {
      const inner = typeof value.conclusion === "string" ? value.conclusion
        : Object.values(value).filter(isScalar).map(formatAgentResultValue).join(" ");
      if (inner) facts.push(`${label}: ${inner}`);
    }
  }
  return facts.join(" · ");
}

function holdsRecords(value: unknown): boolean {
  return Array.isArray(value) ? value.some(isRecord) : isRecord(value) && Object.values(value).some(holdsRecords);
}

/** A result's own fields, then one line per record it holds, never its raw JSON. */
function resultLines(result: Record<string, unknown>): string[] {
  const nested = Object.values(result).flatMap((value): string[] => {
    if (Array.isArray(value)) return value.filter(isRecord).flatMap(resultLines);
    return isRecord(value) && holdsRecords(value) ? resultLines(value) : [];
  });
  return [resultFacts(result), ...nested].filter(Boolean);
}

function canFold(operation: AgentOperationStatus) {
  return operation.status === "completed" && !operation.diffFocused && operation.verification?.passed !== false
    && (operation.calculation?.state ?? "computed") === "computed";
}

export function completedProposalFor(operation: AgentOperationStatus | null, proposals: AgentProposal[]) {
  const source = operation?.proposal;
  if (!operation || !source || !canFold(operation)) return;
  return proposals.find(item => item.status === "confirmed" && item.operation_id === operation.operation_id
    && item.proposal_id === source.proposal_id && item.session_id === source.session_id
    && item.revision === source.revision && item.fingerprint === source.fingerprint);
}

export function resultLabel(operation: AgentOperationStatus) {
  const count = operation.postEstimationResults.length;
  if (count) return count === 1 ? "Results of 1 step" : `Results of ${count} steps`;
  if (operation.stdout?.trim()) return "Program output";
  if (operation.target_run_id) return "Run details";
  return null;
}

const OperationDetails = memo(function OperationDetails({ operation }: { operation: AgentOperationStatus }) {
  const diff = operation.diff_ref;
  const changed = diff?.changed_fields ?? diff?.changed;
  const calculated = operation.calculation?.state;
  const fields = Array.isArray(changed) ? changed.filter((value): value is string => typeof value === "string") : [];
  return (
    <div className="wb-agent-operation" data-record-id={operation.record_id}>
      <div data-testid="agent-operation-status" role="status">
        {operation.operation_id === "operation.multi_step" ? "Analysis" : operation.operation_id} · {calculated && calculated !== "computed" ? CALCULATION_LABEL[calculated] : operation.status}
        {operation.target_run_id && ` · child run ${operation.target_run_id}`}
        {operation.verification?.passed === false && " · verification failed"}
      </div>
      {operation.failure && <p className="wb-agent-operation__failure">{operation.failure}</p>}
      {operation.postEstimationResults.length > 0 && (
        <div data-testid="agent-operation-post-estimation" className="agt-op-results__list">
          {operation.postEstimationResults.map(entry => (
            <div key={entry.artifact_id}>
              <div className="agt-op-results__name">
                {AGENT_POST_ESTIMATION_LABELS[entry.operation_id] ?? entry.operation_id}
                <span> · step {entry.workflow_step_id}</span>
              </div>
              <CalculationNote calculation={operation.calculation?.steps[entry.workflow_step_id]} />
              {resultLines(entry.result).map((line, index) => (
                <div key={index} className="agt-op-results__line">{line}</div>
              ))}
            </div>
          ))}
        </div>
      )}
      {operation.stdout?.trim() && <pre data-testid="agent-operation-stdout">{operation.stdout}</pre>}
      {operation.diffFocused && diff && (
        <div data-testid="agent-operation-diff">
          Diff · {String(diff.kind ?? "operation")}
          {fields.length > 0 && ` · changed: ${fields.join(", ")}`}
          {operation.verification?.passed === true && " · verified"}
        </div>
      )}
    </div>
  );
});

export function AgentOperationResult({ operation, attached = false }: { operation: AgentOperationStatus; attached?: boolean }) {
  if (attached || !canFold(operation)) return <OperationDetails operation={operation} />;
  const label = resultLabel(operation);
  if (!label) return null;
  return (
    <details className="agt-op-results">
      <summary>{label}</summary>
      <OperationDetails operation={operation} />
    </details>
  );
}
