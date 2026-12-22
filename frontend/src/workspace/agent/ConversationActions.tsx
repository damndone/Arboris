import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { listRecents } from "../../launcher/recents";
import { forkAgentSession, moveAgentConversation, updateAgentConversation } from "../../workbench/agent/agentApi";
import { ChevronIcon } from "../icons";
import { copyText, localConversationUrl, publicMessages, type Conversation, type Preference } from "./conversationList";

const paths = {
  pin: "M9 2l5 5-2 1-2 3-.5 2-6-6 2-.5 3-2zM6 10l-4 4",
  edit: "M2 14l1-4 8-8a2 2 0 0 1 3 3l-8 8zM10 3l3 3",
  share: "M8 10V2M5 5l3-3 3 3M2 9v4l1 1h10l1-1V9",
  copy: "M6 6h8v8H6zM3 10H2V2h8v1",
  unread: "M1 8Q8-3 15 8Q8 19 1 8zM6 8a2 2 0 1 0 4 0a2 2 0 1 0-4 0",
  project: "M7 13H2V3h5l2 2h5v3M2 7h9M9 12h6l-2-2M15 12l-2 2",
  section: "M2 4h1m3 0h8M2 8h1m3 0h8M2 12h1m3 0h8",
  fork: "M2 3h4l7 10M9 13h4V9M2 13h4l7-10M9 3h4v4",
  window: "M6 13H2V3h11v4M2 6h11M9 9h6v5H9z",
  archive: "M2 3h12v3H2zM3 6v7h10V6M6 9h4",
  remove: "M2 4h12M6 2h4M4 4l1 10h6l1-10M7 7v4M9 7v4",
};
type Action = keyof typeof paths;
type Entries = Awaited<ReturnType<typeof publicMessages>>;

export function ConversationActions({ item, projectRoot, preference, sections, change, close, refresh, open, removed, active, canSwitch }: {
  item: Conversation;
  projectRoot: string;
  preference: Preference;
  sections: string[];
  change: (next: Preference) => void;
  close: () => void;
  refresh: () => Promise<void>;
  open: (id: string, prompt?: string | null) => void;
  removed: () => void;
  active: boolean;
  canSwitch: boolean;
}) {
  const [page, setPage] = useState<Action | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [entries, setEntries] = useState<Entries | null>(null);
  const [text, setText] = useState("");
  const panel = useRef<HTMLDivElement>(null);
  const owner = item.origin_root ?? projectRoot;
  const id = item.origin_session_id ?? item.session_id;
  const url = localConversationUrl(owner, id);
  const openWindow = () => window.open(url, "_blank", "noopener,noreferrer,popup");
  const targets = [...new Set([owner, ...listRecents().map(entry => entry.root)])].filter(root => root !== projectRoot);
  const back = () => {
    if (page) { setPage(null); setError(""); }
    else close();
  };
  const enter = (next: Action) => {
    setText(next === "edit" ? item.title : "");
    setError("");
    setPage(next);
  };

  useEffect(() => {
    const controls = panel.current;
    if (!controls) return;
    const target = controls.querySelector("input") ?? controls.querySelector<HTMLElement>(
      "button:enabled:not(.ws-conv__back, .ws-conv__danger)",
    ) ?? controls.querySelector("button");
    target?.focus();
  }, [page]);

  useEffect(() => {
    if (page !== "fork") return;
    let cancelled = false;
    setEntries(null);
    publicMessages(owner, id).then(messages => {
      if (!cancelled) setEntries(messages);
    }).catch(reason => {
      if (!cancelled) setError(reason instanceof Error ? reason.message : "Could not read messages.");
    });
    return () => { cancelled = true; };
  }, [page, owner, id]);

  const perform = async (task: () => unknown, reload = false) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await task();
      if (!panel.current) return;
      if (reload) await refresh();
      if (panel.current) close();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not complete the action.");
    } finally {
      setBusy(false);
    }
  };
  const move = (destination: string) => perform(async () => {
    if (active || item.trashed || destination === projectRoot) throw new Error("Choose a different project for an inactive conversation.");
    await moveAgentConversation(owner, id, destination);
    if (panel.current) removed();
  }, true);

  const keyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.metaKey || event.ctrlKey || event.altKey || event.nativeEvent.isComposing) return;
    if (event.key === "Escape") {
      event.stopPropagation();
      event.preventDefault();
      back();
      return;
    }
    if (event.target instanceof HTMLInputElement) return;
    const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled"));
    if (["ArrowUp", "ArrowDown"].includes(event.key)) {
      const index = buttons.indexOf(event.target as HTMLButtonElement);
      event.preventDefault();
      buttons[(index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length]?.focus();
    } else if (event.key === "ArrowLeft") back();
    else if (event.key === "ArrowRight") buttons.find(button => button === event.target && button.dataset.submenu)?.click();
    else if (!event.repeat) {
      const match = buttons.find(button => button.dataset.shortcut === event.key.toUpperCase());
      if (match) { event.preventDefault(); match.click(); }
    }
  };

  const row = (action: Action, title: string, run?: () => void, shortcut?: string, disabled = false) => (
    <button type="button" data-action={action} data-shortcut={shortcut} data-submenu={!run && !shortcut && action !== "remove" || undefined}
      disabled={disabled || busy} onClick={run ?? (() => enter(action))}>
      <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.35">
        <path d={paths[action]} />
      </svg>
      <span>{title}</span>
      {shortcut ? <kbd aria-hidden="true">{shortcut}</kbd> : !run && action !== "remove" && <ChevronIcon direction="right" />}
    </button>
  );
  const submit = () => {
    const cleaned = text.trim();
    if (!cleaned) return;
    if (page === "edit") void perform(() => updateAgentConversation(owner, id, { title: cleaned }), true);
    else if (page === "section") void perform(() => change({ section: cleaned, pinned: false }));
    else if (page === "project") void move(cleaned);
  };
  const transcript = async () => (await publicMessages(owner, id))
    .map(entry => (entry.role === "user" ? "You" : "Arboris") + "\n" + entry.content).join("\n\n");
  const download = async () => {
    const content = await transcript();
    if (!panel.current) return;
    const file = URL.createObjectURL(new Blob([content], { type: "text/plain;charset=utf-8" }));
    const anchor = document.createElement("a");
    anchor.download = "Arboris conversation.txt";
    anchor.href = file;
    anchor.click();
    window.setTimeout(URL.revokeObjectURL.bind(URL, file), 1000);
  };
  const fork = (entryId: string) => perform(async () => {
    const { session, restored_prompt } = await forkAgentSession(owner, id, entryId);
    if (panel.current) open(session.session_id, restored_prompt);
  }, true);
  return (
    <div ref={panel} className="ws-conv__actions" role="group" aria-label={"Actions for " + item.title} onKeyDown={keyDown}>
      <button type="button" className="ws-conv__back" aria-label="Back" onClick={back} disabled={busy}>
        <ChevronIcon direction="left" /><span>{item.title}</span>
      </button>
      {error && <p className="ws-conv__error" role="alert">{error}</p>}
      {!page && <>
        {row("pin", preference.pinned ? "Unpin" : "Pin", () => void perform(() => change({ pinned: !preference.pinned })), "P")}
        {row("edit", "Rename", undefined, "R")}
        {row("share", "Share")}
        {row("copy", "Copy")}
        <hr />
        {row("unread", preference.unread ? "Mark as read" : "Mark as unread", () => void perform(() => change({ unread: !preference.unread })), "U")}
        {row("project", "Move to project", undefined, undefined, active || Boolean(item.trashed))}
        {row("section", "Move to section")}
        <hr />
        {row("fork", "Fork", undefined, undefined, active || !canSwitch || Boolean(item.trashed))}
        <hr />
        {row("window", "Open in new window", () => { openWindow(); close(); }, "W", Boolean(item.trashed))}
        <hr />
        {item.trashed
          ? row("archive", "Restore", () => void perform(() => updateAgentConversation(owner, id, { trashed: false, archived: false }), true))
          : <>
            {row("archive", item.archived ? "Restore" : "Archive", () => void perform(async () => {
              await updateAgentConversation(owner, id, { archived: !item.archived });
              if (!item.archived && panel.current) removed();
            }, true), undefined, active)}
            {row("remove", "Delete…", undefined, undefined, active)}
          </>}
      </>}
      {page === "remove" && <div className="ws-conv__confirm" role="alertdialog" aria-label="Delete conversation">
        <p>Move “{item.title}” to Deleted? You can restore it. Results, proposals and the analysis ledger stay.</p>
        <button type="button" className="ws-conv__danger" disabled={busy || active} onClick={() => void perform(async () => {
          await updateAgentConversation(owner, id, { trashed: true });
          if (panel.current) removed();
        }, true)}>Delete</button>
        <button type="button" onClick={back}>Cancel</button>
      </div>}
      {page === "project" && <>
        <p>Move this listing only. The conversation still opens in its original project.</p>
        {targets.map(root => <button type="button" key={root} disabled={busy || active} onClick={() => void move(root)}>{root}</button>)}
      </>}
      {page === "section" && <>
        <button type="button" onClick={() => void perform(() => change({ section: "", pinned: false }))}>No section</button>
        {sections.map(name => <button type="button" key={name} onClick={() => void perform(() => change({ section: name, pinned: false }))}>{name}</button>)}
      </>}
      {(page === "edit" || page === "section" || page === "project") && (
        <form className="ws-conv__rename" onSubmit={event => { event.preventDefault(); submit(); }}>
          <input aria-label={page === "edit" ? "Conversation title" : page === "section" ? "New section" : "Project folder"}
            placeholder={page === "project" ? "Project folder" : page === "section" ? "New section" : "Conversation title"}
            maxLength={page === "edit" ? 120 : page === "section" ? 64 : undefined}
            value={text} onChange={event => setText(event.target.value)} />
          <button type="submit" disabled={busy || !text.trim() || (page === "project" && (active || text.trim() === projectRoot))}>
            {page === "project" ? "Move" : "Save"}
          </button>
        </form>
      )}
      {(page === "share" || page === "copy") && <>
        {page === "share" && <p>This local link only works on this device. The text file includes your messages and replies.</p>}
        <button type="button" onClick={() => void perform(() => copyText(url))}>Copy local link</button>
        {page === "copy" && <>
          <button type="button" onClick={() => void perform(() => copyText(item.title))}>Copy title</button>
          <button type="button" onClick={() => void perform(() => copyText(id))}>Copy conversation ID</button>
          <button type="button" disabled={busy} onClick={() => void perform(async () => {
            const text = await transcript();
            if (panel.current) await copyText(text);
          })}>Copy messages</button>
        </>}
        {page === "share" && <button type="button" disabled={busy} onClick={() => void perform(download)}>Save messages as text</button>}
      </>}
      {page === "fork" && <>
        <p>Start a new conversation from a message.</p>
        {entries?.slice().reverse().map(entry => (
          <button type="button" key={entry.entry_id}
            title={item.origin_root && entry.role === "user" ? "Open the original project to edit a question." : undefined}
            disabled={busy || active || !canSwitch || (Boolean(item.origin_root) && entry.role === "user")}
            onClick={() => void fork(entry.entry_id)}>
            <span>{entry.role === "user" ? "You" : "Arboris"} · {entry.content.slice(0, 96)}</span>
          </button>
        ))}
      </>}
    </div>
  );
}
