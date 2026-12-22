import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import "./infoHint.css";

const BUBBLE_GAP = 6;
const VIEWPORT_MARGIN = 8;

/** An explanation kept out of the layout: a small info button that shows it on hover, focus or tap. */
export function InfoHint({
  children,
  label,
  id: givenId,
}: {
  children: ReactNode;
  /** Names what is explained, for example "About weights"; screen readers read it as the button's name. */
  label: string;
  /** Lets the control the hint explains point at the same text with `aria-describedby`. */
  id?: string;
}) {
  const generatedId = useId();
  const id = givenId ?? generatedId;
  const buttonRef = useRef<HTMLButtonElement>(null);
  const bubbleRef = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<CSSProperties>({});

  useLayoutEffect(() => {
    if (!open) return;
    const button = buttonRef.current?.getBoundingClientRect();
    const bubble = bubbleRef.current?.getBoundingClientRect();
    if (!button || !bubble) return;
    const maxLeft = window.innerWidth - bubble.width - VIEWPORT_MARGIN;
    const left = Math.max(VIEWPORT_MARGIN, Math.min(button.left + button.width / 2 - bubble.width / 2, maxLeft));
    const below = button.bottom + BUBBLE_GAP;
    const fitsBelow = below + bubble.height <= window.innerHeight - VIEWPORT_MARGIN;
    const top = fitsBelow ? below : Math.max(VIEWPORT_MARGIN, button.top - BUBBLE_GAP - bubble.height);
    setPosition({ left, top });
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, { capture: true, passive: true });
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, { capture: true });
      window.removeEventListener("resize", close);
    };
  }, [open]);

  return (
    <span
      className="info-hint"
      data-open={open ? "true" : undefined}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        ref={buttonRef}
        type="button"
        className="info-hint__button"
        aria-label={label}
        aria-describedby={id}
        aria-expanded={open}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen((value) => !value)}
        onKeyDown={(event) => {
          if (event.key === "Escape" && open) {
            event.preventDefault();
            setOpen(false);
          }
        }}
      >
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
          <circle cx="8" cy="8" r="6.25" />
          <path d="M8 7.25v4" />
          <path d="M8 4.75h.01" strokeWidth="2" />
        </svg>
      </button>
      {createPortal(
        <span
          ref={bubbleRef}
          id={id}
          role="tooltip"
          className="info-hint__bubble"
          data-open={open ? "true" : undefined}
          style={position}
        >
          {children}
        </span>,
        document.body,
      )}
    </span>
  );
}
