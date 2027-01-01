import type { ComponentType } from "react";
import { useTheme } from "../theme";
import { AppearanceIcon, ChevronIcon, ComposeIcon, ConnectIcon, MemoryIcon, ShieldIcon, TransformIcon } from "../workspace/icons";
import { SETTINGS_TITLES } from "./settingsSection";
import type { SettingsSection, settingsGroups } from "./settingsSection";
import "./settings.css";

const ICONS: Record<SettingsSection, ComponentType> = {
  providers: ConnectIcon,
  appearance: AppearanceIcon,
  instructions: ComposeIcon,
  permissions: ShieldIcon,
  memory: MemoryIcon,
  extensions: TransformIcon,
};

const THEME_NAMES = { light: "Light", dark: "Dark", system: "Auto" };

export function SettingsIndex({ groups, provider, onOpen }: {
  groups: ReturnType<typeof settingsGroups>;
  provider: string;
  onOpen: (section: SettingsSection) => void;
}) {
  const { theme } = useTheme();
  const values: Partial<Record<SettingsSection, string>> = { providers: provider, appearance: THEME_NAMES[theme] };
  return (
    <nav className="settings-index" aria-label="Settings sections">
      {groups.map(({ title, sections }) => (
        <section key={title ?? "app"} aria-label={title ?? undefined}>
          {title ? <h2 className="settings-index__title">{title}</h2> : null}
          <ul className="settings-index__group">
            {sections.map((section) => {
              const Icon = ICONS[section];
              return (
                <li key={section}>
                  <button type="button" className="settings-index__row" onClick={() => onOpen(section)}>
                    <span className="settings-index__icon"><Icon /></span>
                    <span className="settings-index__name">{SETTINGS_TITLES[section]}</span>
                    {values[section] ? <span className="settings-index__value">{values[section]}</span> : null}
                    <span className="settings-index__chevron"><ChevronIcon direction="right" /></span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </nav>
  );
}
