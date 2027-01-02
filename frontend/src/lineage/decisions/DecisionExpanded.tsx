import type { ReactNode } from "react";
import "../tokens/lineage.css";
import type { DecisionPoint } from "../types";
import { getDPDisplay } from "./decisionRegistry";

export interface DecisionExpandedProps {
  dp: DecisionPoint;
}

export function DecisionExpanded({ dp }: DecisionExpandedProps) {
  const d = getDPDisplay(dp.decision_id, dp);
  const params = dp.reason?.chosen_params ?? {};
  const alts = d.displayAlternatives(params);
  const checks = dp.contestability.assumption_checks_needed;
  // Skip evidence rows whose value is undefined — happens when dp.reason is
  // null (so chosen_params is empty) but the registry declares evidenceFields.
  // Before this filter the UI rendered literal "y_unique: undefined".
  const evidence = (d.evidenceFields ?? [])
    .map((k) => ({ key: k, value: params[k] }))
    .filter((e) => e.value !== undefined);

  const sec = (label: string, content: ReactNode) => (
    <div style={{ marginTop: 16 }}>
      <div className="ln-section-label" style={{ marginBottom: 4 }}>
        {label}
      </div>
      <div style={{ fontSize: "var(--text-body)", lineHeight: 1.5 }}>{content}</div>
    </div>
  );

  return (
    <div
      className="ln-card"
      style={{
        background: "var(--bg-card-2)",
        borderRadius: 12,
        padding: 18,
      }}
    >
      <div style={{ fontSize: "var(--text-section)", fontWeight: 600, marginBottom: 14 }}>
        {d.title}
      </div>

      {sec(
        "Selected choice",
        <div style={{ fontSize: "var(--text-section)", fontWeight: 600 }}>
          {d.displaySelected(dp.selected)}
        </div>,
      )}

      {sec("Why this was chosen", d.whyLong(params))}

      {sec(
        "What to confirm",
        <div style={{ color: "var(--orange)" }}>{d.confirmPrompt}</div>,
      )}

      {alts.length > 0 &&
        sec(
          "Alternatives",
          <div style={{ color: "var(--label-secondary)" }}>
            {alts.join(" · ")}
          </div>,
        )}

      {(checks.length > 0 || evidence.length > 0) &&
        sec(
          "Evidence",
          <ul
            style={{
              margin: "4px 0 0 18px",
              color: "var(--label-secondary)",
              fontSize: "var(--text-ui)",
            }}
          >
            {evidence.map((e) => (
              <li key={e.key}>
                {e.key}: {String(e.value)}
              </li>
            ))}
            {checks.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>,
        )}

      {sec(
        "Technical",
        <div>
          <code
            style={{
              fontFamily: "var(--font-mono)",
              color: "var(--label-secondary)",
              fontSize: "var(--text-ui)",
            }}
          >
            ID: {dp.decision_id}
          </code>
          <div
            style={{
              color: "var(--label-tertiary)",
              fontSize: "var(--text-small)",
              marginTop: 4,
            }}
          >
            Source: {dp.source}
          </div>
        </div>,
      )}
    </div>
  );
}
