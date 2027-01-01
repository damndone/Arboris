import { isRunTerminal } from "../api";
import { UNKNOWN, type RunOutcome } from "./useFailureReasons";

const TITLES: Readonly<Record<string, string>> = {
  blocked: "Analysis blocked",
  cancelled: "Analysis stopped",
  failed: "Analysis failed",
  interrupted: "Analysis interrupted",
  partial: "Analysis finished in part",
  PERSISTENCE_INCOMPLETE: "Results not fully saved",
};

/** What a reader must know before the content of an analysis; null for one that completed or whose status is unknown. */
export function outcomeTitle(status: string | undefined): string | null {
  if (!status || status === UNKNOWN) return null;
  return isRunTerminal(status) ? TITLES[status] ?? null : "Analysis running";
}

export function RunOutcomeNotice({ outcome, onOpenProject }: { outcome: RunOutcome; onOpenProject: () => void }) {
  const title = outcomeTitle(outcome.status);
  if (!title) return null;
  return (
    <section className="ws-outcome" role="status" data-status={outcome.status} data-testid="run-outcome-notice">
      <h2>{title}</h2>
      {outcome.reason && <p>{outcome.reason.full}</p>}
      <button type="button" className="ws-button" onClick={onOpenProject}>Open project</button>
    </section>
  );
}
