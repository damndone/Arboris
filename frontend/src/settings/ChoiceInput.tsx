import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, InputHTMLAttributes, KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { ChevronIcon } from "../workspace/icons";
import "./choiceInput.css";

export interface Choice {
  value: string;
  /** Shown first; the value then follows as the detail unless `detail` says something else. */
  label?: string;
  detail?: string;
}

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "list" | "role"> & {
  value: string;
  choices: readonly Choice[];
  onChange: (value: string) => void;
  /** Replaces `onChange` for a choice taken from the list. */
  onPick?: (choice: Choice) => void;
};

const GAP = 4;
const MARGIN = 8;
const TALLEST = 260;
const ROOM_WANTED = 160;

/** A text field that also lists known answers; anything else can still be typed. */
export function ChoiceInput({ value, choices, onChange, onPick, onKeyDown, onBlur, ...input }: Props) {
  const listId = useId();
  const fieldRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState(false);
  const [active, setActive] = useState(-1);
  const [position, setPosition] = useState<CSSProperties>({});

  const needle = value.trim().toLowerCase();
  const shown = typed && needle
    ? choices.filter((choice) => `${choice.value} ${choice.label ?? ""}`.toLowerCase().includes(needle))
    : choices;
  const listed = open && shown.length > 0;

  function show() {
    setTyped(false);
    setActive(choices.findIndex((choice) => choice.value === value));
    setOpen(true);
  }

  function pick(choice: Choice) {
    if (onPick) onPick(choice);
    else onChange(choice.value);
    setOpen(false);
  }

  useLayoutEffect(() => {
    if (!listed) return;
    const field = fieldRef.current?.getBoundingClientRect();
    if (!field) return;
    const below = window.innerHeight - field.bottom - GAP - MARGIN;
    const above = field.top - GAP - MARGIN;
    const upward = below < ROOM_WANTED && above > below;
    setPosition({
      left: field.left,
      width: field.width,
      maxHeight: Math.min(TALLEST, upward ? above : below),
      ...(upward ? { bottom: window.innerHeight - field.top + GAP } : { top: field.bottom + GAP }),
    });
  }, [listed]);

  useLayoutEffect(() => {
    if (listed) listRef.current?.children[active]?.scrollIntoView?.({ block: "nearest" });
  }, [listed, active]);

  useEffect(() => {
    if (!listed) return undefined;
    const close = (event: Event) => {
      if (!(event.target instanceof Node && listRef.current?.contains(event.target))) setOpen(false);
    };
    window.addEventListener("scroll", close, { capture: true, passive: true });
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, { capture: true });
      window.removeEventListener("resize", close);
    };
  }, [listed]);

  function onKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!choices.length) return;
      event.preventDefault();
      if (!listed) show();
      else setActive((index) => (index + (event.key === "ArrowDown" ? 1 : index < 0 ? 0 : -1) + shown.length) % shown.length);
    } else if (event.key === "Enter" && listed && shown[active]) {
      event.preventDefault();
      pick(shown[active]);
    } else if (event.key === "Escape" && listed) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
    } else onKeyDown?.(event);
  }

  if (!choices.length) {
    return <input {...input} value={value} onKeyDown={onKeyDown} onBlur={onBlur} onChange={(event) => onChange(event.target.value)} />;
  }
  return (
    <div ref={fieldRef} className="choice-input">
      <input
        autoComplete="off"
        {...input}
        className="choice-input__field"
        ref={inputRef}
        role="combobox"
        aria-expanded={listed}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={listed && active >= 0 ? `${listId}-${active}` : undefined}
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
          setTyped(true);
          setActive(-1);
          setOpen(true);
        }}
        onClick={() => { if (!listed) show(); }}
        onKeyDown={onKey}
        onBlur={(event) => { setOpen(false); onBlur?.(event); }}
      />
      <span
        className="choice-input__toggle"
        aria-hidden="true"
        onClick={(event) => event.preventDefault()}
        onMouseDown={(event) => {
          event.preventDefault();
          if (input.disabled) return;
          inputRef.current?.focus();
          if (listed) setOpen(false);
          else show();
        }}
      >
        <ChevronIcon direction="down" />
      </span>
      {listed ? createPortal(
        <ul ref={listRef} id={listId} role="listbox" className="choice-input__list" style={position}>
          {shown.map((choice, index) => {
            const detail = choice.detail ?? (choice.label && choice.label !== choice.value ? choice.value : undefined);
            return (
              <li
                key={choice.value}
                id={`${listId}-${index}`}
                role="option"
                aria-selected={choice.value === value}
                data-active={index === active}
                onMouseEnter={() => setActive(index)}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => pick(choice)}
              >
                <span>{choice.label ?? choice.value}</span>
                {detail ? <small>{detail}</small> : null}
              </li>
            );
          })}
        </ul>,
        document.body,
      ) : null}
    </div>
  );
}
