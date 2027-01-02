import { createContext, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import "../launcher/launcher.css";

type Leave = (go: () => void) => void;

const Unsaved = createContext<{ mark: (unsaved: boolean) => void; leave: Leave }>({
  mark: () => undefined,
  leave: (go) => go(),
});

/** Runs the way out at once, or asks first while a settings form holds unsaved changes. */
export function useLeaveSettings(): Leave {
  return useContext(Unsaved).leave;
}

/** A settings form says whether it holds changes that leaving would lose. */
export function useUnsavedChanges(unsaved: boolean) {
  const { mark } = useContext(Unsaved);
  useEffect(() => {
    if (!unsaved) return undefined;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    mark(true);
    window.addEventListener("beforeunload", warn);
    return () => {
      mark(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [mark, unsaved]);
}

export function UnsavedChangesGuard({ children }: { children: ReactNode }) {
  const unsaved = useRef(false);
  const [wayOut, setWayOut] = useState<{ go: () => void } | null>(null);
  const guard = useMemo(() => ({
    mark: (next: boolean) => {
      unsaved.current = next;
    },
    leave: (go: () => void) => (unsaved.current ? setWayOut({ go }) : go()),
  }), []);
  return (
    <Unsaved.Provider value={guard}>
      {children}
      {wayOut ? (
        <DiscardDialog
          onKeep={() => setWayOut(null)}
          onDiscard={() => {
            setWayOut(null);
            wayOut.go();
          }}
        />
      ) : null}
    </Unsaved.Provider>
  );
}

function DiscardDialog({ onKeep, onDiscard }: { onKeep: () => void; onDiscard: () => void }) {
  const keep = useRef<HTMLButtonElement>(null);
  const discard = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    keep.current?.focus();
    return () => previous?.focus?.();
  }, []);

  const onKeyDown = (event: KeyboardEvent) => {
    event.stopPropagation();
    if (event.key === "Escape") onKeep();
    if (event.key !== "Tab") return;
    event.preventDefault();
    (document.activeElement === keep.current ? discard : keep).current?.focus();
  };

  return createPortal(
    <div
      className="launcher-dialog-backdrop"
      onKeyDown={onKeyDown}
      onClick={(event) => {
        if (event.target === event.currentTarget) onKeep();
      }}
    >
      <div className="launcher-dialog" role="alertdialog" aria-modal="true" aria-labelledby="discard-title">
        <header className="launcher-dialog__head">
          <h2 id="discard-title">Discard unsaved changes?</h2>
        </header>
        <div className="launcher-dialog__actions">
          <button ref={discard} type="button" className="ws-button ws-button--danger" onClick={onDiscard}>Discard</button>
          <button ref={keep} type="button" className="ws-button ws-button--primary" onClick={onKeep}>Keep editing</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
