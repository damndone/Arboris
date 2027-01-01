import type { Schema } from "../../apiTypes";
import "./modelResult.css";

export type Calculation = Schema<"CalculationOutcome">;

export const CALCULATION_LABEL: Record<Calculation["state"], string> = {
  computed: "Completed",
  partial: "Partly computed",
  not_applicable: "Method not applicable",
  refused: "Not computed",
  failed: "Failed",
  blocked: "Blocked",
  cancelled: "Cancelled",
  pending: "Pending",
};

/** Whether the method itself said why there is no result, or only part of one. */
export const explained = (calculation: Calculation | undefined): calculation is Calculation =>
  Boolean(calculation?.reason && ["partial", "not_applicable", "refused"].includes(calculation.state));

/** Why a method gave no result, and the methods that take these inputs. */
export function CalculationNote({ calculation, offered, onUse }: {
  calculation: Calculation | undefined;
  offered?: (operationId: string) => boolean;
  onUse?: (operationId: string) => void;
}) {
  if (!explained(calculation)) return null;
  const alternatives = calculation.alternatives ?? [];
  return (
    <div className="rs-calculation" role="note" data-state={calculation.state}>
      <p>{calculation.reason}</p>
      {alternatives.length > 0 && (
        <p className="rs-calculation__use">
          <span>Use instead:</span>
          {alternatives.map(({ operation_id, title }) => onUse && offered?.(operation_id)
            ? <button key={operation_id} type="button" onClick={() => onUse(operation_id)}>{title}</button>
            : <span key={operation_id} className="rs-calculation__name">{title}</span>)}
        </p>
      )}
    </div>
  );
}
