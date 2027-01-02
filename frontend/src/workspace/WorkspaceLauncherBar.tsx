// v1.9.0 — the top bar on the project list: the same chrome as a project,
// with nothing project-specific in it yet.

import { useLeaveSettings } from "../settings/unsavedChanges";
import { ThemeToggle } from "../theme";
import { BrandIcon, SettingsIcon } from "./icons";
import "./workspace.css";
import "./workspaceTopbar.css";

export function WorkspaceLauncherBar({ onOpenSettings, settingsOpen = false }: {
  onOpenSettings?: () => void;
  settingsOpen?: boolean;
}) {
  const leave = useLeaveSettings();
  return (
    <div className="ws-topbar__row ws-topbar__row--launcher" data-testid="workspace-launcher-bar">
      <div className="ws-topbar__start">
        <span className="ws-topbar__brand ws-topbar__brand--static">
          <BrandIcon />
          <span className="ws-topbar__wordmark">Arboris</span>
        </span>
      </div>
      <div className="ws-topbar__end">
        <ThemeToggle />
        {onOpenSettings ? (
          <button type="button" className="ws-icon-button" aria-label="Settings" aria-pressed={settingsOpen} title={settingsOpen ? "Close settings" : "Settings"} onClick={() => leave(onOpenSettings)}>
            <SettingsIcon />
          </button>
        ) : null}
      </div>
    </div>
  );
}
