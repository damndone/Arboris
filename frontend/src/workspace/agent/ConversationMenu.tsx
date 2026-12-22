import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useAgentSurfaceOptional, type AgentSurfaceContextValue } from "../../workbench/agent/AgentSurfaceContext";
import { listAgentConversations, updateAgentConversation } from "../../workbench/agent/agentApi";
import { messageTime } from "../../workbench/agent/transcript/turns";
import { useProjectRootOptional } from "../../workbench/ProjectRootContext";
import { ChevronIcon, ComposeIcon, MoreIcon } from "../icons";
import { ConversationActions } from "./ConversationActions";
import { conversationKey, groupedConversations, localConversationUrl, readPreferences, savePreference, type Conversation } from "./conversationList";
import "./conversationMenu.css";

const message = (reason: unknown) => reason instanceof Error ? reason.message : String(reason);

function activity(item: Conversation, agent?: AgentSurfaceContextValue) {
  if (agent?.isSubmitting || agent?.confirmationBusyId != null
      || ["working", "running", "cancelling", "queued"].includes(agent?.sessionStatus ?? "")) return "working";
  if (agent?.proposals?.some(proposal => proposal.status === "pending")) return "waiting";
  return item.activity ?? "idle";
}

function ConversationStatus({ state }: { state: string }) {
  const label = ({ working: "Working", waiting: "Needs input", failed: "Stopped", completed: "Completed" } as Record<string, string>)[state];
  if (!label) return null;
  return <span role="img" aria-label={label} title={label} className="ws-conv__status" data-state={state} />;
}

export function ConversationMenu() {
  const agent = useAgentSurfaceOptional();
  const projectRoot = useProjectRootOptional();
  if (!agent || !projectRoot || !agent.openConversation || !agent.newConversation) return null;
  return <ProjectConversations key={projectRoot} projectRoot={projectRoot} agent={agent} />;
}

function ProjectConversations({ projectRoot, agent }: { projectRoot: string; agent: AgentSurfaceContextValue }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Conversation[]>([]);
  const [preferences, setPreferences] = useState(() => readPreferences(projectRoot));
  const [showArchived, setShowArchived] = useState(false);
  const [deleted, setDeleted] = useState(false);
  const [query, setQuery] = useState("");
  const [actionsFor, setActionsFor] = useState<string | null>(null);
  const [error, setError] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const revision = useRef(0);
  const sessionId = agent.sessionId;
  const close = () => { setOpen(false); setActionsFor(null); };

  const load = useCallback(async () => {
    const request = ++revision.current;
    try {
      const response = await listAgentConversations(projectRoot, showArchived || deleted);
      if (request === revision.current) setItems(response.conversations);
    } catch (reason) {
      if (request === revision.current) setError(message(reason));
    }
  }, [projectRoot, showArchived, deleted]);


  const firstQuestion = agent.messages.find(entry => entry.role === "user")?.entry_id;
  useEffect(() => {
    if (open || sessionId) void load();
    if (!open) return () => { revision.current++; };
    const reload = () => {
      if (document.visibilityState === "hidden") return;
      void load();
    };
    const timer = window.setInterval(reload, 5000);
    const syncPreferences = () => setPreferences(readPreferences(projectRoot));
    window.addEventListener("storage", syncPreferences);
    return () => {
      revision.current++;
      window.clearInterval(timer);
      window.removeEventListener("storage", syncPreferences);
    };
  }, [load, projectRoot, sessionId, open, firstQuestion]);

  useLayoutEffect(() => {
    const anchor = root.current;
    const menu = popup.current;
    if (!open || !anchor || !menu) return;
    const position = () => {
      const box = anchor.getBoundingClientRect();
      const below = window.innerHeight - box.bottom - 14;
      const above = box.top - 14;
      const upwards = above > below && below < 400;
      menu.style.left = Math.max(8, Math.min(box.left, window.innerWidth - menu.offsetWidth - 8)) + "px";
      menu.style.top = upwards ? "auto" : box.bottom + 6 + "px";
      menu.style.bottom = upwards ? window.innerHeight - box.top + 6 + "px" : "auto";
      menu.style.maxHeight = Math.min(560, Math.max(100, upwards ? above : below)) + "px";
    };
    const outside = (event: Event) => {
      const target = event.target as Node;
      if (!anchor.contains(target) && !menu.contains(target)) close();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (actionsFor) setActionsFor(null);
      else close();
    };
    position();
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    window.addEventListener("resize", position);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
      window.removeEventListener("resize", position);
    };
  }, [open, actionsFor]);

  useEffect(() => {
    if (actionsFor && !items.some(item => conversationKey(item) === actionsFor)) setActionsFor(null);
  }, [items, actionsFor]);

  const current = items.find(item => !item.origin_root && item.session_id === sessionId);
  const action = items.find(item => conversationKey(item) === actionsFor);
  const visible = items.filter(item => deleted ? item.trashed : !item.trashed && (showArchived || !item.archived));
  const groups = groupedConversations(visible, preferences, query);
  const sections = [...new Set(Object.values(preferences).flatMap(pref => pref.section ? [pref.section] : []))].sort();
  const canSwitch = !agent.isSubmitting && agent.confirmationBusyId == null && !agent.planBusy;
  const showActions = (item: Conversation) => { setActionsFor(conversationKey(item)); setOpen(true); };
  const select = (item: Conversation, id = item.origin_session_id ?? item.session_id, prompt?: string | null) => {
    if (!canSwitch) return;
    const key = conversationKey(item);
    if (preferences[key]?.unread) {
      try {
        setPreferences(savePreference(projectRoot, key, { unread: false }));
      } catch (reason) {
        setError(message(reason));
      }
    }
    close();
    if (item.origin_root) window.location.assign(localConversationUrl(item.origin_root, id));
    else {
      if (id !== sessionId) agent.openConversation?.(id);
      if (prompt != null) agent.setPrompt(prompt);
    }
  };

  return (
    <div className="ws-conv" ref={root} onPointerDown={event => event.stopPropagation()}>
      <button type="button" className="ws-conv__current" aria-haspopup="dialog" aria-expanded={open}
        title="Conversations in this project"
        onContextMenu={event => { if (current) { event.preventDefault(); showActions(current); } }}
        onClick={() => open ? close() : setOpen(true)}>
        <span className="ws-conv__label">{current?.title ?? agent.conversationTitle ?? (sessionId || firstQuestion ? "Conversation" : "New conversation")}</span>
        <ChevronIcon direction="down" />
      </button>
      <button type="button" className="ws-icon-button" aria-label="New conversation" title="New conversation"
        disabled={!canSwitch || !sessionId} onClick={() => { close(); agent.newConversation?.(); }}>
        <ComposeIcon />
      </button>
      {open && createPortal(
        <div ref={popup} className="ws-conv__panel" role="dialog" aria-label="Conversations">
          {action ? <ConversationActions key={JSON.stringify([projectRoot, sessionId, conversationKey(action)])} item={action} projectRoot={projectRoot}
            preference={preferences[conversationKey(action)] ?? {}} sections={sections}
            change={change => setPreferences(savePreference(projectRoot, conversationKey(action), change))}
            active={activity(action, action === current ? agent : undefined) === "working"}
            canSwitch={canSwitch} close={() => setActionsFor(null)} refresh={load}
            open={(id, prompt) => select(action, id, prompt)}
            removed={() => { if (action === current) agent.newConversation?.(); }}
          /> : <>
            <input type="search" className="ws-conv__search" aria-label="Search conversations"
              placeholder="Search conversations" value={query} onChange={event => setQuery(event.target.value)} />
            {error && <p className="ws-conv__error" role="alert">{error}</p>}
            {current && <div className="ws-conv__notifications">
              <label>
                <input type="checkbox" aria-label="Notify on this Mac"
                  checked={current.desktop_notifications ?? false}
                  disabled={current.desktop_notifications_supported === false}
                  onChange={(event) => {
                    const enabled = event.target.checked;
                    void updateAgentConversation(projectRoot, current.session_id, { desktop_notifications: enabled })
                      .then(load).catch(reason => setError(message(reason)));
                  }} />
                Notify on this Mac
              </label>
              <p>For this conversation on the backend Mac while the backend keeps running, even after closing this window. macOS controls whether notices appear.</p>
              {current.desktop_notifications_supported === false && <p>Available only when the backend runs on this Mac.</p>}
              {current.desktop_notification_status === "submitted" && <p role="status">Notification submitted to macOS; visible delivery is not confirmed.</p>}
              {current.desktop_notification_status === "failed" && <p role="alert">Notification failed. No automatic retry; details remain in the conversation audit.</p>}
              {current.desktop_notification_status === "unknown" && <p role="alert">Notification outcome is unknown. No automatic retry; inspect the conversation audit.</p>}
            </div>}
            <ul className="ws-conv__list">
              {!groups.length && <li className="ws-conv__empty">{query ? "No conversation matches." : deleted ? "Deleted is empty." : "No conversations yet."}</li>}
              {groups.map(([section, rows]) => rows.map((item, index) => {
                const key = conversationKey(item);
                const state = activity(item, item === current ? agent : undefined);
                return <li key={key} className="ws-conv__item" aria-current={item === current ? "true" : undefined}
                  data-unread={preferences[key]?.unread || undefined}
                  onContextMenu={event => { event.preventDefault(); showActions(item); }}>
                  {!index && (section !== "" || groups.length > 1) && <strong className="ws-conv__section">{section === null ? "Pinned" : section || "Conversations"}</strong>}
                  <button type="button" className="ws-conv__open" disabled={!canSwitch && !deleted}
                    onClick={() => deleted ? showActions(item) : select(item)}>
                    <span className="ws-conv__title">{item.title}</span>
                    <span className="ws-conv__meta" title={item.origin_root ?? undefined}>
                      {item.about} · {messageTime(item.last_active)}{item.archived ? " · archived" : ""}
                      {item.origin_root ? " · opens in original project" : ""}
                    </span>
                  </button>
                  <ConversationStatus state={state} />
                  <button type="button" className="ws-icon-button ws-conv__more" aria-label={"Actions for " + item.title}
                    onClick={() => showActions(item)}>
                    <MoreIcon />
                  </button>
                </li>;
              }))}
            </ul>
            <div className="ws-conv__archived">
              <label><input type="checkbox" checked={showArchived} disabled={deleted} onChange={event => setShowArchived(event.target.checked)} />
                Show archived</label>
              <button type="button" onClick={() => { setQuery(""); setDeleted(!deleted); }}>{deleted ? "Back to conversations" : "Deleted"}</button>
            </div>
          </>}
        </div>, document.body)}
    </div>
  );
}
