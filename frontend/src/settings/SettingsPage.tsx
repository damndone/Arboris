import type { ReactNode } from "react";
import { ChevronIcon } from "../workspace/icons";
import { useLeaveSettings } from "./unsavedChanges";
import "./settings.css";

/** One level of Settings: a head that stays in view while the page scrolls, and the page under it. */
export function SettingsPage({ testId, titleId, title, back, actions, notice, children }: {
  testId: string;
  titleId: string;
  title: string;
  /** `label` is what the button shows; `name` is what it is called when the label alone is ambiguous. */
  back: { label: string; name: string; onClick: () => void };
  actions?: ReactNode;
  /** What went right or wrong; it stays in view with the head. */
  notice?: ReactNode;
  children: ReactNode;
}) {
  const leave = useLeaveSettings();
  return (
    <div role="dialog" aria-labelledby={titleId} data-testid={testId} className="settings-page">
      <div className="settings-page__body">
        <header className="settings-page__head">
          <button type="button" className="settings-page__back" aria-label={back.name} onClick={() => leave(back.onClick)}>
            <ChevronIcon direction="left" />
            {back.label}
          </button>
          <h1 id={titleId}>{title}</h1>
          {actions ? <div className="settings-page__actions">{actions}</div> : null}
          {notice ? <div className="settings-page__notice">{notice}</div> : null}
        </header>
        {children}
      </div>
    </div>
  );
}
