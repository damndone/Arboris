import type { Schema } from "../../apiTypes";
import { rootToSlug } from "../../workbench/projectSlug";
import { getAgentSession } from "../../workbench/agent/agentApi";

export type Conversation = Schema<"AgentConversation">;
export type Preference = { pinned?: boolean; unread?: boolean; section?: string };
export type Preferences = Record<string, Preference>;

export function conversationKey(item: Conversation) {
  return JSON.stringify([item.origin_root, item.origin_session_id ?? item.session_id]);
}

const preferencesKey = (root: string) => "workbench:agent-list:" + root;

export function readPreferences(root: string): Preferences {
  try {
    const raw = JSON.parse(localStorage.getItem(preferencesKey(root)) ?? "{}");
    const result: Preferences = Object.create(null);
    for (const [key, value] of Object.entries(raw)) {
      if (!value || typeof value !== "object") continue;
      const { pinned, unread, section } = value as Preference;
      result[key] = {
        pinned: pinned === true, unread: unread === true,
        section: typeof section === "string" ? section.slice(0, 64) : "",
      };
    }
    return result;
  } catch {
    return {};
  }
}

export function savePreference(root: string, key: string, change: Preference) {
  const entries = readPreferences(root);
  entries[key] = { ...entries[key], ...change };
  localStorage.setItem(preferencesKey(root), JSON.stringify(entries));
  return entries;
}

export function groupedConversations(items: Conversation[], prefs: Preferences, search: string) {
  const needle = search.trim().toLowerCase();
  const groups = new Map<string | null, Conversation[]>();
  for (const item of items) {
    const pref = prefs[conversationKey(item)];
    const section = pref?.section ?? "";
    if (needle && ![item.title, item.about, section].join(" ").toLowerCase().includes(needle)) continue;
    const key = pref?.pinned ? null : section;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  const priority = (name: string | null) => name === null ? 0 : name ? 1 : 2;
  return [...groups.entries()].sort(([a], [b]) => priority(a) - priority(b) || (a ?? "").localeCompare(b ?? ""));
}

export function localConversationUrl(root: string, id: string) {
  const link = new URL("/p/" + rootToSlug(root) + "/graph", window.location.origin);
  link.searchParams.set("agent_session", id);
  return link.href;
}

export async function publicMessages(root: string, id: string) {
  const session = await getAgentSession(root, id);
  if (session.session_id !== id) throw new Error("Could not verify this conversation.");
  const entries = session.messages.filter(entry => entry.role === "user"
    || (entry.role === "assistant" && entry.stop_reason !== "tool_calls" && entry.stop_reason !== "revised" && !entry.withdrawn_by && !entry.error));
  if (!entries.length) throw new Error("No messages are available.");
  return entries;
}

export async function copyText(text: string) {
  if (!navigator.clipboard?.writeText) throw new Error("Clipboard access is unavailable.");
  await navigator.clipboard.writeText(text);
}
