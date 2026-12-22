import { useEffect, useRef, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { CloseIcon, LineageIcon } from "../../workspace/icons";
import "./newAnalysisDialog.css";

const TITLE_ID = "new-analysis-title";

/** A centered card that holds the start of a new chain in the project's graph. */
export function NewAnalysisDialog({
  onClose,
  children,
}: {
  onClose: () => void;
  children: ReactNode;
}) {
  const cardRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const first = cardRef.current?.querySelector<HTMLElement>(
      ".new-analysis__body input:not([disabled]), .new-analysis__body select:not([disabled]), .new-analysis__body button:not([disabled])",
    );
    (first ?? cardRef.current)?.focus();
    return () => previous?.focus?.();
  }, []);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    event.stopPropagation();
    onClose();
  };

  return createPortal(
    <div className="new-analysis-backdrop" onKeyDown={onKeyDown}>
      <div
        ref={cardRef}
        className="new-analysis"
        role="dialog"
        aria-modal="true"
        aria-labelledby={TITLE_ID}
        data-testid="new-analysis-dialog"
        tabIndex={-1}
      >
        <header className="new-analysis__head">
          <span className="new-analysis__icon" aria-hidden="true"><LineageIcon /></span>
          <h2 id={TITLE_ID}>New analysis</h2>
          <button type="button" className="new-analysis__close" onClick={onClose} aria-label="Close">
            <CloseIcon />
          </button>
        </header>
        <div className="new-analysis__body">{children}</div>
      </div>
    </div>,
    document.body,
  );
}
