import { useEffect, useState } from "react";
import { fetchRunDetail, isRunTerminal } from "../api";
import { failureReason } from "./runOverview";

type Reason = NonNullable<ReturnType<typeof failureReason>>;

/** How an analysis ended, or where it stands, with the recorded reason when it did not succeed. */
export interface RunOutcome {
  status: string;
  reason: Reason | null;
}

export const UNKNOWN = "unknown";

const known = new Map<string, RunOutcome>();

/** The outcome of the given runs; null until it is read. A finished run never changes, so each is read once. */
export function useRunOutcomes(projectRoot: string, runIds: readonly string[]): (runId: string) => RunOutcome | null {
  const [, refresh] = useState(0);
  const wanted = runIds.join("\n");
  useEffect(() => {
    if (!projectRoot || !wanted) return undefined;
    let live = true;
    const missing = wanted.split("\n").filter((runId) => !isRunTerminal(known.get(`${projectRoot}\n${runId}`)?.status));
    void Promise.all(missing.map((runId) => fetchRunDetail(projectRoot, runId).then(
      (detail) => known.set(`${projectRoot}\n${runId}`, { status: detail.status ?? UNKNOWN, reason: failureReason(detail.errors) }),
      () => known.set(`${projectRoot}\n${runId}`, { status: UNKNOWN, reason: null }),
    ))).then(() => live && missing.length > 0 && refresh((n) => n + 1));
    return () => {
      live = false;
    };
  }, [projectRoot, wanted]);
  return (runId) => known.get(`${projectRoot}\n${runId}`) ?? null;
}

/** Why the given runs failed; null for one that did not. */
export function useFailureReasons(projectRoot: string, runIds: readonly string[]): (runId: string) => Reason | null {
  const outcome = useRunOutcomes(projectRoot, runIds);
  return (runId) => outcome(runId)?.reason ?? null;
}
