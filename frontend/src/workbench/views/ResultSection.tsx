import { useState, type ReactNode } from "react";
import { InfoHint } from "../../theme/InfoHint";
import "./tables.css";

/** One bordered block of the Tables page: the same header for every kind of result. */
export function ResultSection({
  id,
  title,
  count,
  hint,
  actions,
  collapsed,
  testId,
  children,
}: {
  id?: string;
  title: string;
  count?: number;
  hint?: ReactNode;
  actions?: ReactNode;
  /** Set for a block that can be folded away; its value is how the block starts. */
  collapsed?: boolean;
  testId?: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(!collapsed);
  const heading = <>{title}{count !== undefined && <span className="rs-card__count">{count}</span>}</>;
  return (
    <section id={id} className="rs-card" data-testid={testId} aria-label={title}>
      <header className="rs-card__head">
        <h3>
          {collapsed === undefined ? heading : (
            <button type="button" className="rs-card__toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
              <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m6 4 4 4-4 4" /></svg>
              {heading}
            </button>
          )}
        </h3>
        {hint && <InfoHint label={`About ${title.toLowerCase()}`}>{hint}</InfoHint>}
        {actions && <div className="rs-card__actions">{actions}</div>}
      </header>
      <div className="rs-card__body" hidden={!open}>{children}</div>
    </section>
  );
}

/** The first rows or tiles of a long list, with one control for the rest. */
export function useFirst<T>(items: readonly T[], limit: number): { shown: readonly T[]; more: ReactNode } {
  const [all, setAll] = useState(false);
  if (items.length <= limit) return { shown: items, more: null };
  return {
    shown: all ? items : items.slice(0, limit),
    more: (
      <button type="button" className="rs-more" aria-expanded={all} onClick={() => setAll(!all)}>
        {all ? "Show fewer" : `Show all ${items.length}`}
      </button>
    ),
  };
}
