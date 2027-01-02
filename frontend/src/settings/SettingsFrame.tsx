import type { ReactNode } from "react";
import { UnsavedChangesGuard } from "./unsavedChanges";
import "../workspace/workspace.css";
import "./settings.css";

/** Settings under the top bar of the place it was opened from, which stays in view on every page. */
export function SettingsFrame({ bar, children }: { bar: ReactNode; children: ReactNode }) {
  return (
    <UnsavedChangesGuard>
      <div className="ws-page settings-frame">
        <header className="ws-topbar" role="banner">{bar}</header>
        {children}
      </div>
    </UnsavedChangesGuard>
  );
}
