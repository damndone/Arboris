import "../tokens/lineage.css";
import type { DecisionPoint } from "../types";
import { getDPDisplay } from "./decisionRegistry";

export interface DecisionCardProps {
  dp: DecisionPoint;
  expanded: boolean;
  onToggle: () => void;
}

export function DecisionCard({ dp, expanded, onToggle }: DecisionCardProps) {
  const display = getDPDisplay(dp.decision_id, dp);
  const params = dp.reason?.chosen_params ?? {};
  const selected = display.displaySelected(dp.selected);
  const why = display.whyShort(params);
  const alts = display.displayAlternatives(params).join(" · ");
  const needsReview = ["needed", "failed"].includes(
    dp.contestability.review_status,
  );

  return (
    <button type="button" onClick={onToggle} aria-expanded={expanded} className="ln-card ln-decision">
      <span className="ln-decision__body">
        <span className="ln-decision__title">
          {needsReview && <span data-testid="dp-warn-icon" title="Needs your choice">⚠</span>}
          <strong>{display.title}</strong>
          <em>{selected}</em>
        </span>
        {why && <span>{why}</span>}
        {alts && <span className="ln-decision__alternatives">Alternatives: {alts}</span>}
      </span>
      <span className="ln-decision__more" aria-hidden="true">›</span>
    </button>
  );
}
