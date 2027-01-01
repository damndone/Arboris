/* frontend/src/theme/ThemeToggle.tsx
 * V1.5.1 T6 — 3-state segmented control: Light / Auto / Dark.
 *
 * "Auto" maps to `theme="system"` — the effective rendering tracks the OS.
 * Active state derives from `useTheme().theme` (the user's choice), NOT
 * `effective`, so the user can see they picked Auto even when the OS
 * happens to resolve to dark.
 *
 * One thumb slides under the choices; it carries a day sky or a night sky.
 */

import type { ReactNode } from "react";
import { useTheme, type ThemeChoice } from "./ThemeProvider";

interface Option {
  value: ThemeChoice;
  label: string;
  face: ReactNode;
}

function SunGlyph() {
  return (
    <svg className="theme-toggle__glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <circle cx="8" cy="8" r="3.1" fill="currentColor" />
      <path
        d="M8 1.6v1.7M8 12.7v1.7M14.4 8h-1.7M3.3 8H1.6M12.5 3.5l-1.2 1.2M4.7 11.3l-1.2 1.2M12.5 12.5l-1.2-1.2M4.7 4.7 3.5 3.5"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

function MoonGlyph() {
  return (
    <svg className="theme-toggle__glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <path d="M13.2 9.9A5.6 5.6 0 0 1 6.1 2.8a5.6 5.6 0 1 0 7.1 7.1z" fill="currentColor" />
    </svg>
  );
}

const OPTIONS: ReadonlyArray<Option> = [
  { value: "light", label: "Light theme", face: <SunGlyph /> },
  { value: "system", label: "Use system theme", face: "Auto" },
  { value: "dark", label: "Dark theme", face: <MoonGlyph /> },
];

export interface ThemeToggleProps {
  className?: string;
}

export function ThemeToggle({ className }: ThemeToggleProps): JSX.Element {
  const { theme, effective, setTheme } = useTheme();
  return (
    <div
      role="radiogroup"
      aria-label="Theme"
      className={["theme-toggle", className].filter(Boolean).join(" ")}
      data-choice={theme}
    >
      <span className="theme-toggle__thumb" aria-hidden="true">
        <span className="theme-toggle__sky" />
        <span className="theme-toggle__night" />
      </span>
      {OPTIONS.map((opt) => {
        const active = theme === opt.value;
        return (
          <button
            key={opt.value}
            type="button"
            role="radio"
            aria-checked={active}
            aria-label={opt.label}
            title={
              opt.value === "system"
                ? `${opt.label} · currently ${effective}`
                : opt.label
            }
            data-active={active ? "true" : undefined}
            data-resolved={opt.value === "system" ? effective : undefined}
            onClick={() => setTheme(opt.value)}
            className="theme-toggle__btn"
          >
            <span
              className={opt.value === "system" ? "theme-toggle__auto" : undefined}
              aria-hidden="true"
            >
              {opt.face}
            </span>
          </button>
        );
      })}
    </div>
  );
}
