import type { RunDetail, RunSummary } from "../api";
import { displayTerm } from "../format/terms";
import type { ForestViewModel, HeadSetNode } from "../lineage/api/graphViewTypes";
import { formatRelativeTime } from "../lineage/runRail/runFormat";
import { humanize } from "../workbench/views/tableViewData";
import { groupCounts } from "../format/numbers";

/** One saved coefficient, as the graph already reports it. */
export interface KeyResult {
  label: string;
  estimate: number;
  lower: number | null;
  upper: number | null;
  p: number | null;
}

/** What one analysis did, joined from the run list and the project graph. */
export interface RunOverview {
  runId: string;
  /** Position in the project, oldest first: "Analysis 3". */
  number: number;
  status: string;
  startedAt: string | null;
  outcome: string | null;
  predictors: string[];
  mode: string | null;
  model: string | null;
  observations: string | null;
  covariance: string | null;
  result: KeyResult | null;
  modelNodeKey: string | null;
}

export interface DatasetOverview {
  nodeKey: string;
  name: string;
  size: string | null;
  runIds: string[];
}

type ReportCard = NonNullable<HeadSetNode["cardPreview"]>;
type Coefficient = NonNullable<ReportCard["report"]>["coefficients"][number];

/** How the graph says that it had no main coefficient to go by and took the first one. */
const NO_MAIN_COEFFICIENT = /^First saved (non-intercept )?coefficient/;

/** The mode of a run that only registers an uploaded table. */
const UPLOAD_SOURCE_RUN_MODE = "notebook_source";

const INTERCEPT = /^(intercept|const|\(intercept\)|_cons)$/i;

function started(run: Pick<RunSummary, "started_at">): number {
  const at = Date.parse(run.started_at ?? "");
  return Number.isNaN(at) ? 0 : at;
}

/** A labelled part of a node card's lines, such as "n=" in "n=3,908 · y=wage". */
function cardValue(node: HeadSetNode | undefined, prefix: string): string | null {
  const part = (node?.cardPreview?.lines ?? [])
    .flatMap((line) => groupCounts(line).split(" · "))
    .find((text) => text.startsWith(prefix));
  return part ? part.slice(prefix.length).trim() : null;
}

/**
 * The coefficient a one-line summary shows. The graph's main coefficient wins (a
 * recorded estimand, a focal or an instrumented variable). Without one it is the
 * first predictor the user listed that has a slope, else the first slope. The
 * choice never looks at p-values.
 */
export function keyCoefficient(card: Pick<ReportCard, "detail" | "report"> | null | undefined, predictors: readonly string[]): Coefficient | null {
  const report = card?.report;
  if (!report) return null;
  const slopes = report.coefficients.filter((item) => item.estimate !== null && (item.parameter_role
    ? ["slope", "aggregate", "treatment_contrast"].includes(item.parameter_role) : !INTERCEPT.test(item.term)));
  if (!NO_MAIN_COEFFICIENT.test(card?.detail ?? "")) return slopes.find((item) => item.term === report.default_term) ?? null;
  return predictors.map((name) => slopes.find((item) => item.term === name)).find(Boolean) ?? slopes[0] ?? null;
}

function keyResult(node: HeadSetNode | undefined, predictors: readonly string[]): KeyResult | null {
  const chosen = keyCoefficient(node?.cardPreview, predictors);
  if (!chosen || chosen.estimate === null) return null;
  return {
    label: chosen.parameter_role ? chosen.label || chosen.term : displayTerm(chosen.label || chosen.term),
    estimate: chosen.estimate,
    lower: chosen.saved_interval?.lower ?? null,
    upper: chosen.saved_interval?.upper ?? null,
    p: chosen.p_value,
  };
}

function modelName(node: HeadSetNode | undefined): string | null {
  return node ? node.cardPreview?.title ?? humanize(node.title.replace(/ \(primary\)$/, "")) : null;
}

function modelOf(forest: ForestViewModel | null | undefined, runId: string | undefined): HeadSetNode | undefined {
  return forest?.nodes.find((node) => node.kind === "model" && !node.isDraft && runId !== undefined && node.runs.includes(runId));
}

/** The model a run fitted, by the name its card shows. */
export function modelNameOf(forest: ForestViewModel | null | undefined, runId: string): string | undefined {
  return modelName(modelOf(forest, runId)) ?? undefined;
}

/** Every analysis in the project, newest first. */
export function runOverviews(runs: readonly RunSummary[], forest: ForestViewModel | null | undefined): RunOverview[] {
  const models = new Map<string, HeadSetNode>();
  const reports = new Map<string, HeadSetNode>();
  for (const node of forest?.nodes ?? []) {
    if (node.isDraft || (node.kind !== "model" && node.kind !== "report")) continue;
    const target = node.kind === "model" ? models : reports;
    for (const runId of node.runs) if (!target.has(runId)) target.set(runId, node);
  }
  const known = runs.filter((run) => typeof run.run_id === "string" && run.run_id.length > 0);
  return [...known]
    .sort((a, b) => started(b) - started(a))
    .map((run, index) => {
      const model = models.get(run.run_id);
      const predictors = run.x ?? [];
      return {
        runId: run.run_id,
        number: known.length - index,
        status: run.status ?? "unknown",
        startedAt: run.started_at ?? null,
        outcome: run.y ?? null,
        predictors,
        mode: run.mode ?? null,
        model: modelName(model),
        observations: cardValue(model, "n="),
        covariance: cardValue(model, "Covariance: "),
        result: keyResult(reports.get(run.run_id), predictors),
        modelNodeKey: model?.nodeKey ?? null,
      };
    });
}

/** The imported files behind the project's analyses, in the order they were first used. */
export function datasetOverviews(forest: ForestViewModel | null | undefined): DatasetOverview[] {
  return (forest?.nodes ?? [])
    .filter((node) => node.kind === "dataset_stage" && node.opNodeId === "stage:raw" && !node.isDraft)
    .map((node) => ({
      nodeKey: node.nodeKey,
      name: node.cardPreview?.title ?? node.title,
      size: node.summary ? groupCounts(node.summary).replace(/^Raw:\s*/, "").replace(/ cols$/, " columns") : null,
      runIds: node.runs,
    }));
}

/** "wage on educ, age" with a long list of predictors cut short. */
export function formulaText(run: Pick<RunOverview, "outcome" | "predictors" | "mode">, shown = Infinity): string {
  if (!run.outcome) return !run.mode ? "—" : run.mode === UPLOAD_SOURCE_RUN_MODE ? "Imported data" : humanize(run.mode);
  if (run.predictors.length === 0) return run.outcome;
  const rest = run.predictors.length - shown;
  const names = rest > 1 ? `${run.predictors.slice(0, shown).join(", ")} +${rest}` : run.predictors.join(", ");
  return `${run.outcome} on ${names}`;
}

export function isBlockingIssue(issue: {severity?: string | null}): boolean {
  return issue.severity?.toUpperCase() === "BLOCKER";
}

/** Why a run failed, from its recorded blocking issue: the first line, and the whole text. */
export function failureReason(errors: RunDetail["errors"] | null | undefined): { short: string; full: string } | null {
  const issue = errors?.issues?.find((item) => isBlockingIssue(item) && item.message?.trim());
  const full = issue?.message?.trim();
  if (!full) return null;
  const line = full.split("\n").map((text) => text.trim()).find(Boolean) ?? full;
  const sentence = /^.*?[.!?](?=\s|$)/.exec(line)?.[0] ?? line;
  return { short: sentence, full };
}

/** One line for the folded bottom panel: the newest estimate on the map and how many analyses there are. */
export function projectSummary(forest: ForestViewModel | null | undefined): string | null {
  const heads = [...(forest?.heads ?? [])].sort((a, b) => (b.createdAt ?? "").localeCompare(a.createdAt ?? ""));
  const model = modelOf(forest, heads[0]?.runId);
  if (!model) return null;
  const outcome = cardValue(model, "y=");
  return [
    `Latest: ${modelName(model)}${outcome ? ` for ${outcome}` : ""}`,
    formatRelativeTime(heads[0].createdAt),
    `${heads.length} ${heads.length === 1 ? "analysis" : "analyses"}`,
  ].join(" · ");
}
