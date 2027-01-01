import type { RunOverview } from "../runOverview";
import { describeEvent, describeWho, type Disclosure } from "./timelineEvents";

type Entry = Disclosure["entries"][number];

export type TimelineGroup = "models" | "tests" | "descriptives" | "data";

export interface TimelineItem {
  id: string;
  at: string | null;
  title: string;
  who: string | null;
  failed: boolean;
  groups: TimelineGroup[];
  /** Kept by the Workbench for the record; the user did nothing here. */
  system: boolean;
  /** The analysis this made. */
  run: RunOverview | null;
  /** The analysis it worked on. */
  source: RunOverview | null;
  entry: Entry | null;
}

const GROUP_OF: Readonly<Record<string, TimelineGroup>> = {
  model: "models",
  inferential: "tests",
  descriptive: "descriptives",
  data_change: "data",
};

/** The same ledger line read through several analyses counts once. */
export function mergeLedgers(ledgers: readonly Disclosure[]): Entry[] {
  const seen = new Map<string, Entry>();
  for (const entry of ledgers.flatMap((ledger) => ledger.entries)) {
    const key = JSON.stringify([entry.at, entry.what, entry.who, entry.summary]);
    const known = seen.get(key);
    if (!known || (!known.run_id && entry.run_id)) seen.set(key, entry);
  }
  return [...seen.values()];
}

/** Everything that happened, newest first: each analysis with its result, and every recorded action around it. */
export function timelineItems(entries: readonly Entry[], runs: readonly RunOverview[]): TimelineItem[] {
  const byId = new Map(runs.map((run) => [run.runId, run]));
  const madeBy = new Map<string, Entry>();
  for (const entry of entries) {
    if (entry.what.startsWith("run.") && entry.produced_run_id && byId.has(entry.produced_run_id)) madeBy.set(entry.produced_run_id, entry);
  }
  const absorbed = new Set(madeBy.values());
  const made = runs.map((run): TimelineItem => {
    const entry = madeBy.get(run.runId) ?? null;
    return {
      id: `run:${run.runId}`,
      at: run.startedAt,
      title: run.model ?? "Analysis",
      who: entry ? describeWho(entry.who) : null,
      failed: run.status === "failed" || run.status === "blocked",
      groups: ["models"],
      system: false,
      run,
      source: null,
      entry,
    };
  });
  const recorded = entries.filter((entry) => !absorbed.has(entry)).map((entry, index): TimelineItem => ({
    id: `${entry.at}:${entry.what}:${index}`,
    at: entry.at,
    title: describeEvent(entry),
    who: describeWho(entry.who),
    failed: entry.status === "failed",
    groups: [...new Set((entry.categories ?? []).flatMap((category) => GROUP_OF[category] ?? []))],
    system: /^workbench\b/i.test(entry.who),
    run: null,
    source: byId.get(entry.run_id ?? "") ?? null,
    entry,
  }));
  const time = (item: TimelineItem) => Date.parse(item.at ?? "") || 0;
  return [...recorded.reverse(), ...made].sort((a, b) => time(b) - time(a));
}
