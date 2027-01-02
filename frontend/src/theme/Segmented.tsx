import { useEffect, useLayoutEffect, useRef, type HTMLAttributes, type MutableRefObject, type RefObject } from "react";
import "./segmented.css";

const CHOSEN = '[aria-selected="true"], [aria-pressed="true"], [aria-current]';

function chosenIn(track: HTMLElement): HTMLElement | null {
  return Array.from(track.children).find((child): child is HTMLElement => child instanceof HTMLElement && child.matches(CHOSEN)) ?? null;
}

/** Lays the thumb under the chosen segment; only its transform animates, so the page is never laid out again. */
function placeThumb(thumb: HTMLElement, chosen: HTMLElement | null, slides: boolean) {
  const shown = thumb.dataset.shown === "true";
  if (!chosen) {
    thumb.dataset.shown = "false";
    return;
  }
  const from = slides && shown ? thumb.getBoundingClientRect() : null;
  thumb.style.transition = "none";
  thumb.style.transform = "none";
  thumb.style.left = `${chosen.offsetLeft}px`;
  thumb.style.top = `${chosen.offsetTop}px`;
  thumb.style.width = `${chosen.offsetWidth}px`;
  thumb.style.height = `${chosen.offsetHeight}px`;
  thumb.dataset.shown = "true";
  const to = from && thumb.getBoundingClientRect();
  if (from && to && from.width > 0 && to.width > 0) {
    thumb.style.transform = `translate(${from.left - to.left}px, ${from.top - to.top}px) scaleX(${from.width / to.width})`;
  }
  thumb.getBoundingClientRect();
  thumb.style.transition = "";
  thumb.style.transform = "";
}

export interface SegmentedProps extends HTMLAttributes<HTMLElement> {
  /** A navigation landmark instead of a plain group. */
  as?: "div" | "nav";
  /** `track` sits on its own filled track; `bar` marks a place in a full-width row. */
  variant?: "track" | "bar";
  trackRef?: RefObject<HTMLElement>;
}

/** A row of choices whose thumb slides to the chosen one. The chosen child carries aria-selected, aria-pressed or aria-current. */
export function Segmented({ as: Tag = "div", variant = "track", trackRef, className, children, ...rest }: SegmentedProps) {
  const own = useRef<HTMLElement | null>(null);
  const thumb = useRef<HTMLSpanElement>(null);
  const last = useRef<HTMLElement | null>(null);

  useLayoutEffect(() => {
    if (!own.current || !thumb.current) return;
    const chosen = chosenIn(own.current);
    if (chosen === last.current) return;
    last.current = chosen;
    placeThumb(thumb.current, chosen, true);
  });

  useEffect(() => {
    const track = own.current;
    if (!track || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(() => {
      const mark = thumb.current;
      const chosen = last.current;
      if (!mark || !chosen) return;
      const settled = mark.offsetLeft === chosen.offsetLeft && mark.offsetTop === chosen.offsetTop
        && mark.offsetWidth === chosen.offsetWidth && mark.offsetHeight === chosen.offsetHeight;
      if (!settled) placeThumb(mark, chosen, false);
    });
    observer.observe(track);
    return () => observer.disconnect();
  }, []);

  return (
    <Tag
      {...rest}
      ref={(element: HTMLElement | null) => {
        own.current = element;
        if (trackRef) (trackRef as MutableRefObject<HTMLElement | null>).current = element;
      }}
      className={["segmented", className].filter(Boolean).join(" ")}
      data-variant={variant}
    >
      <span ref={thumb} className="segmented__thumb" aria-hidden="true" />
      {children}
    </Tag>
  );
}
