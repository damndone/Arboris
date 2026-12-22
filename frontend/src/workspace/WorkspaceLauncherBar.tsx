// v1.9.0 — the top bar on the project list: the same chrome as a project,
// with nothing project-specific in it yet.

import { ThemeToggle } from "../theme";
import { BrandIcon, SettingsIcon } from "./icons";
import "./workspace.css";
import "./workspaceTopbar.css";

export function WorkspaceLauncherBar({ onOpenSettings }: { onOpenSettings?: () => void }) {
  return (
    <div className="ws-topbar__row" data-testid="workspace-launcher-bar">
      <div className="ws-topbar__start">
        <span className="ws-topbar__brand ws-topbar__brand--static">
          <BrandIcon />
          <span>Arboris</span>
        </span>
      </div>
      <span />
      <div className="ws-topbar__end">
        <ThemeToggle />
        {onOpenSettings ? (
          <button type="button" className="ws-icon-button" aria-label="Settings" title="Settings" onClick={onOpenSettings}>
            <SettingsIcon />
          </button>
        ) : null}
      </div>
    </div>
  );
}
