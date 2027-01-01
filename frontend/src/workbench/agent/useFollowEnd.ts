import { useCallback, useLayoutEffect, useRef, type RefObject } from "react";

const NEAR_END = 24;

/** Keep a scrolling log at its end until its reader moves up or opens something in it, and again once they return.
 *
 * Only an upward move of the position is the reader's: when a bar opens, or a chart inside loads, the end
 * moves away while the position stays. Browsers report a scroll one frame late, so a distance from the end
 * alone cannot tell the two apart. */
export function useFollowEnd(ref: RefObject<HTMLElement | null>, identity: unknown): () => void {
  const following = useRef(true);
  const lastTop = useRef(0);
  const observer = useRef<ResizeObserver | null>(null);
  const observed = useRef(new WeakSet<Element>());
  const note = useCallback(() => {
    const log = ref.current;
    if (!log) return;
    const top = log.scrollTop;
    const beyond = log.scrollHeight - log.clientHeight - top;
    if (beyond <= 1) following.current = true;
    else if (top <= lastTop.current - 1) following.current = false;
    else if (top > lastTop.current && beyond <= NEAR_END) following.current = true;
    if (beyond <= 1 || Math.abs(top - lastTop.current) >= 1) lastTop.current = top;
  }, [ref]);
  const follow = useCallback(() => {
    const log = ref.current;
    if (!log) return;
    note();
    if (!following.current) return;
    log.scrollTop = log.scrollHeight;
    lastTop.current = log.scrollTop;
  }, [ref, note]);
  useLayoutEffect(() => {
    following.current = true;
    lastTop.current = 0;
    observed.current = new WeakSet();
    const log = ref.current;
    if (!log) return;
    const opened = () => {
      const wasFollowing = following.current;
      following.current = false;
      requestAnimationFrame(() => {
        const beyond = log.scrollHeight - log.clientHeight - log.scrollTop;
        if (wasFollowing && beyond <= NEAR_END) following.current = true;
      });
    };
    log.addEventListener("scroll", note, { passive: true });
    log.addEventListener("click", opened);
    observer.current = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(follow);
    observer.current?.observe(log);
    return () => {
      log.removeEventListener("scroll", note);
      log.removeEventListener("click", opened);
      observer.current?.disconnect();
      observer.current = null;
    };
  }, [identity, ref, note, follow]);
  useLayoutEffect(() => {
    if (observer.current) {
      for (const child of ref.current?.children ?? []) {
        if (observed.current.has(child)) continue;
        observed.current.add(child);
        observer.current.observe(child);
      }
    }
    follow();
  });
  return follow;
}
