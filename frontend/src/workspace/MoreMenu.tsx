import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { MoreIcon } from "./icons";
import "./moreMenu.css";

export interface MenuAction {
  label: string;
  onSelect: () => void;
  title?: string;
  testId?: string;
  disabled?: boolean;
  danger?: boolean;
}

const GAP = 4;
const MARGIN = 8;

/** The less frequent actions of one item, behind a three-dot button. */
export function MoreMenu({ label, actions }: { label: string; actions: readonly MenuAction[] }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  const items = () => Array.from(menu.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? []);

  useLayoutEffect(() => {
    if (!open || !trigger.current || !menu.current) return;
    const anchor = trigger.current.getBoundingClientRect();
    const { offsetHeight: height, offsetWidth: width, style } = menu.current;
    const below = anchor.bottom + GAP;
    style.top = `${below + height + MARGIN > window.innerHeight ? Math.max(MARGIN, anchor.top - GAP - height) : below}px`;
    style.left = `${Math.max(MARGIN, anchor.right - width)}px`;
    items()[0]?.focus({ preventScroll: true });
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const close = () => setOpen(false);
    const outside = (event: Event) => {
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !trigger.current?.contains(target)) close();
    };
    document.addEventListener("pointerdown", outside, true);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Tab") {
      setOpen(false);
      return;
    }
    const all = items();
    const at = all.indexOf(document.activeElement as HTMLButtonElement);
    const target = { ArrowDown: at + 1, ArrowUp: at - 1 + all.length, Home: 0, End: all.length - 1 }[event.key];
    if (event.key !== "Escape" && target === undefined) return;
    event.preventDefault();
    event.stopPropagation();
    if (target !== undefined) all[target % all.length]?.focus();
    else {
      setOpen(false);
      trigger.current?.focus();
    }
  }

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="ws-icon-button"
        aria-label={label}
        title="More"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((shown) => !shown)}
      >
        <MoreIcon />
      </button>
      {open ? createPortal(
        <div ref={menu} className="more-menu" role="menu" aria-label={label} onKeyDown={onKeyDown}>
          {actions.map((action) => (
            <button
              key={action.label}
              type="button"
              role="menuitem"
              data-testid={action.testId}
              data-danger={action.danger}
              title={action.title}
              disabled={action.disabled}
              onClick={() => {
                setOpen(false);
                trigger.current?.focus();
                action.onSelect();
              }}
            >
              {action.label}
            </button>
          ))}
        </div>,
        document.body,
      ) : null}
    </>
  );
}
