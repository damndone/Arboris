export type SettingsSection = "providers" | "appearance" | "instructions" | "permissions" | "memory" | "extensions";

/** Without a section, Settings opens on its list of entries. */
export type OpenSettings = (section?: SettingsSection) => void;

export const SETTINGS_TITLES: Record<SettingsSection, string> = {
  providers: "LLM providers",
  appearance: "Appearance",
  instructions: "Agent instructions",
  permissions: "Agent permissions",
  memory: "Memory",
  extensions: "Tools and hooks",
};

const NEEDS_AGENT: SettingsSection[] = ["providers", "instructions", "extensions"];
const APP: SettingsSection[] = ["providers", "appearance"];
const PROJECT: SettingsSection[] = ["instructions", "permissions", "memory", "extensions"];

/** The entries that open something here: Agent ones need the Agent, project ones a project. */
export function settingsGroups(agentEnabled: boolean, hasProject: boolean): { title: string | null; sections: SettingsSection[] }[] {
  const usable = (section: SettingsSection) => agentEnabled || !NEEDS_AGENT.includes(section);
  return [
    { title: null, sections: APP.filter(usable) },
    ...(hasProject ? [{ title: "This project", sections: PROJECT.filter(usable) }] : []),
  ];
}
