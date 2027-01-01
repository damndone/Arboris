// v1.9.0 — what the stage's result view shows for a model step, derived from
// the run detail the backend already serves (model_results, the diagnostic
// summary, term labels). Pure functions; the view only lays them out.

import { parameterLabel, parameterRole } from "../../format/terms";
import { coefficientLimits } from "../../format/numbers";
import type { RunDetail } from "../../api";
import type { DecisionViewModel, GraphViewNode } from "../../lineage/api/graphViewTypes";
import { describeInference, sampleCounts } from "../../format/inference";

type ModelResult = NonNullable<RunDetail["model_results"]>[number];
type Rec = Record<string, unknown>;

const rec = (value: unknown): Rec | null =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Rec) : null;
const num = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);
const str = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

/** "model:ols_1" → "ols_1"; null for steps that are not models. */
export function modelIdOf(node: Pick<GraphViewNode, "raw" | "id" | "stage" | "kind">): string | null {
  if (node.stage !== "model" && node.kind !== "model") return null;
  const raw = rec(node.raw);
  const id = str(raw?.id) ?? node.id;
  return id.startsWith("model:") ? id.slice("model:".length) : null;
}

export function pickModelResult(detail: RunDetail | null, modelId: string | null): ModelResult | null {
  const results = detail?.model_results ?? [];
  if (results.length === 0) return null;
  const result = results.find((result) => rec(result)?.model_id === modelId) ?? (modelId === null ? results[0] : null);
  const evidence = rec(detail?.model_family_evidence);
  return result && evidence && rec(result)?.source_contract === "linear_mixed_effects.result" &&
    evidence?.model_id === rec(result)?.model_id && rec(evidence.coefficients)
    ? evidence as unknown as ModelResult : result;
}

export interface CoefficientRow {
  term: string;
  label: string;
  estimate: number | null;
  se: number | null;
  ciLow: number | null;
  ciHigh: number | null;
  p: number | null;
  pDisplay: string | null;
  intercept: boolean;
  role?: string;
}

const INTERCEPT = /^(intercept|const|\(intercept\)|_cons)$/i;

function numbers(c: Rec) {
  const interval = coefficientLimits(c);
  return {
    estimate: num(c.estimate),
    se: num(c.std_error),
    ciLow: interval?.[0] ?? null,
    ciHigh: interval?.[1] ?? null,
    p: num(c.p_value),
    pDisplay: str(c.p_value_display),
  };
}

export function averageDerivatives(result: ModelResult, rows: CoefficientRow[]) {
  const effects = rec(result)?.average_derivatives;
  if (!Array.isArray(effects) || !effects.length) return null;
  const target = str(rec(effects[0])?.target);
  if (!target) return null;
  const terms = new Map(rows.map(row => [row.term, row]));
  const derived: CoefficientRow[] = [];
  for (const value of effects) {
    const effect = rec(value);
    const source = terms.get(str(effect?.term) ?? "");
    if (effect?.basis !== "average_derivative" || effect.target !== target ||
      !source || !isEffectTerm(source) || num(effect.estimate) === null) return null;
    derived.push({...source, ...numbers(effect)});
    terms.delete(source.term);
  }
  return {target, rows: derived};
}

export function coefficientRows(result: ModelResult | null, termLabels: unknown): CoefficientRow[] {
  const coefficients = rec(rec(result)?.coefficients);
  if (!coefficients) return [];
  const labels = rec(termLabels) ?? {};
  const columns = rec(result)?.x_columns;
  const predictors = new Set(rec(result)?.intercept === true && Array.isArray(columns) ? columns : []);
  return Object.entries(coefficients).map(([term, value]) => {
    const c = rec(value) ?? {};
    const role = result ? parameterRole(result, term) : undefined;
    const label = str(labels[term]) ?? str(c.label) ?? term;
    return {
      term,
      role,
      label: parameterLabel(term, role, label, result ?? undefined),
      ...numbers(c),
      intercept: role ? role === "intercept" : !predictors.has(term) && INTERCEPT.test(term),
    };
  });
}

/** The number the result leads with: the declared estimand, else the first slope. */
export function keyCoefficient(rows: CoefficientRow[], result: ModelResult | null): CoefficientRow | null {
  const estimand = rec(rec(result)?.primary_estimand);
  const named = str(estimand?.term) ?? str(estimand?.coefficient) ?? null;
  return rows.find((row) => row.term === named) ?? rows.find((row) => row.role === "treatment_contrast")
    ?? rows.find(isEffectTerm) ?? rows[0] ?? null;
}

export function isEffectTerm(row: CoefficientRow): boolean {
  return !row.intercept && row.role !== "unverified" && row.role !== "cut_point" && row.role !== "log_spacing";
}

export function coefficientCaption(row: CoefficientRow, result: ModelResult): string {
  const model = rec(result);
  if (!isEffectTerm(row)) return row.label;
  if (row.role === "aggregate") return str(model?.aggregate_label) ?? row.label;
  if (row.role === "treatment_contrast") return "Treatment contrast";
  return `${coefficientScale(result) ?? "Coefficient"} · ${row.label}`;
}

export function coefficientScale(result: ModelResult) {
  const model = rec(result);
  const captions: Record<string, string> = {
    probit_index: "Probit index",
    log_count: model?.exposure_col ? "Log rate" : "Log expected count",
    log_odds: "Log-odds",
    ordered_log_odds: "Cumulative log-odds",
    ordered_probit: "Ordered probit index",
  };
  const scale = str(model?.coefficient_scale);
  return scale && Object.prototype.hasOwnProperty.call(captions, scale) ? captions[scale] : null;
}

export interface FitStat {
  label: string;
  value: number;
}

export function fitStats(result: ModelResult | null, {likelihoodOnly = false} = {}): FitStat[] {
  const r = rec(result) ?? {};
  const counts = sampleCounts(r);
  const basic: Array<[string, unknown]> = [
    ["Units", counts.units],
    [counts.units ? "Rows" : "n", counts.rows],
    ["Sample size (basis unverified)", counts.unknown],
    ["R²", r.r_squared],
    ["Adjusted R²", r.r_squared_adj],
  ];
  const criteria = rec(r.information_criteria);
  const full = criteria?.basis === "full_log_likelihood";
  const stats: Array<[string, unknown]> = [
    ...(likelihoodOnly ? [] : basic),
    ["Pseudo R²", r.pseudo_r2],
    ["Log likelihood", r.llf],
    ["Null log likelihood", r.llnull],
    [num(r.df_model) != null ? `LR χ²(${num(r.df_model)})` : "LR χ²", r.llr],
    ["LR p-value", r.llr_pvalue],
    ["Free parameters", full ? criteria?.parameter_count : null],
    [full ? "AIC (log likelihood)" : "AIC", r.aic],
    [full ? "BIC (log likelihood)" : "BIC", r.bic],
  ];
  return stats.flatMap(([label, value]) => (num(value) === null ? [] : [{ label, value: num(value)! }]));
}

export function inferenceLine(result: ModelResult | null): string | null {
  return result ? describeInference(result) : null;
}

export type CheckStatus = "holds" | "caution" | "fails";

export interface CheckSummary {
  status: CheckStatus;
  label: string;
  reasons: string[];
}

export function checkSummary(detail: RunDetail | null): CheckSummary | null {
  const preview = rec(detail?.diagnostic_summary_preview);
  if (!preview || preview.available === false) return null;
  const counts = rec(preview.trust_counts) ?? {};
  const reasons = (Array.isArray(preview.primary_reasons) ? preview.primary_reasons : [])
    .map((reason) => str(rec(reason)?.message))
    .filter((message): message is string => message !== null);
  const blockers = num(counts.blockers) ?? 0;
  const warnings = (num(counts.warnings) ?? 0) + (num(counts.cautions) ?? 0);
  if (blockers > 0) return { status: "fails", label: `${blockers} blocking issue${blockers === 1 ? "" : "s"}`, reasons };
  if (warnings > 0) return { status: "caution", label: `${warnings} to look at`, reasons };
  return { status: "holds", label: "Ready to interpret", reasons };
}

/** Choices the analysis made for the user that still wait for a decision. */
export function pendingChoices(decisions: DecisionViewModel[]): string[] {
  return decisions.filter((d) => d.reviewStatus === "needed").map((d) => d.question);
}

export function effectRatios(result: ModelResult, rows: CoefficientRow[]) {
  const model = rec(result);
  const odds = model?.coefficient_scale === "log_odds";
  if (!odds && model?.coefficient_scale !== "log_count") return null;
  const ratios = rec(odds ? model?.odds_ratios : model?.irr);
  if (!ratios) return null;
  const target = odds ? "Odds" : model?.exposure_col ? "Rate" : "Expected count";
  const effects = rows.flatMap(({term, label, role}) => {
    const entry = rec(ratios[term]);
    if (role !== "slope" || entry?.ratio_unit !== 1) return [];
    const estimate = num(odds ? entry.odds_ratio : entry.irr);
    const lower = num(odds ? entry.ci_lower : entry.irr_ci_lower);
    const upper = num(odds ? entry.ci_upper : entry.irr_ci_upper);
    if (estimate === null || lower === null || upper === null || lower <= 0 || lower > estimate || estimate > upper) return [];
    return [{term, label, estimate, lower, upper}];
  });
  return effects.length ? {target, effects} : null;
}

export function omittedTerms(result: ModelResult): string[] {
  const model = rec(result);
  if ((num(model?.fit_policy_version) ?? 0) < 5 || !Array.isArray(model?.omitted_terms)) return [];
  return model.omitted_terms.flatMap((value) => {
    const row = rec(value);
    const name = str(row?.variable);
    if (!name) return [];
    const reason = row?.reason === "zero_variance" ? "constant" :
      row?.reason === "perfect_collinearity" ? "collinear" : "not estimable";
    return [`${name} (${reason})`];
  });
}
