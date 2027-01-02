// frontend/src/lineage/detail/sections/EstimatedEquationSection.tsx
//
// v1.6.8 — the FITTED equation for a model node, built from the owner run's
// model_results coefficients. RoleGroupsSection below it shows the
// *specification* (`y ~ x1 + x2`); this section shows the *estimate*:
//
//   wage = 1.517 + 1.857·x1 − 0.845·x2 …        (OLS family)
//   logit(P(y=1)) = …                            (logit / binomial)
//   log(E[y]) = …                                (poisson / negbin)
//
// Honesty rules:
//   - Every term carries se / p in its tooltip, so the equation line is a
//     summary, not a replacement for the coefficient table.

import { useEffect, useState } from "react";
import { useLineage } from "../../LineageContext";
import { useResolvedNodeOperationContext } from "../NodeOperationContextProvider";
import { useProjectRootOptional } from "../../../workbench/ProjectRootContext";
import { fetchRunDetail, type ModelResult, type CoefficientRecord } from "../../../api";
import type { GraphViewNode, HeadSetNode } from "../../api/graphViewTypes";
import { nobsBasis } from "../../../format/inference";
import { formatCount, formatPValue } from "../../../format/numbers";
import { displayTerm, fittedLabel, parameterRole } from "../../../format/terms";
import { MethodNotice } from "../../../runResult/EngineProvenanceNotice";
import {CountModelResultCard} from "../../../runResult/CountModelResultCard";

const INTERCEPT_TERMS = new Set(["intercept", "(intercept)", "const", "constant", "1"]);

function fmt(n: number): string {
  return String(Number(n.toPrecision(4)));
}

function termTooltip(label: string, c: CoefficientRecord): string {
  const parts = [`${label}: ${c.estimate != null ? fmt(c.estimate) : "—"}`];
  if (c.std_error != null) parts.push(`se ${fmt(c.std_error)}`);
  const p = c.p_value != null ? formatPValue(c.p_value) : c.p_value_display;
  if (p != null) parts.push(`p ${p}`);
  return parts.join(" · ");
}

/** Left-hand side by estimator family (link functions must not be silently
 *  dropped — a logit equation is NOT `y = …`). */
export function equationLhs(modelType: string | undefined, y: string): string {
  const t = (modelType ?? "").toLowerCase();
  if (t.includes("negative_binomial") || t.includes("negbin")) return `log(E[${y}])`;
  if (t.includes("logit") || t.includes("binomial")) return `logit(P(${y}=1))`;
  if (t.includes("probit")) return `probit(P(${y}=1))`;
  if (t.includes("poisson") || t.includes("negbin")) return `log(E[${y}])`;
  return y;
}

export interface EquationTerm {
  term: string;
  label: string;
  coef: number;
  tooltip: string;
}

export interface EstimatedEquation {
  lhs: string;
  scalar?: EquationTerm;
  intercept: EquationTerm | null;
  terms: EquationTerm[];
  /** meta line: estimator label, n, fit stat, FE note. */
  meta: string;
}

/** Pure builder so the equation semantics are unit-testable without the
 *  fetch/context plumbing. Returns null when there is nothing honest to
 *  render (no finite coefficient estimates). */
export function buildEstimatedEquation(
  result: ModelResult,
  y: string,
): EstimatedEquation | null {
  const model = result as ModelResult & {
    coefficient_scale?: string; exposure_col?: string; aggregate_label?: string; fit_review?: unknown[];
  };
  if (model.fit_review?.length) return null;
  const entries = Object.entries(result.coefficients ?? {});
  if (!entries.length || entries.some(([, c]) => !Number.isFinite(c.estimate))) return null;
  let intercept: EquationTerm | null = null;
  let scalar: EquationTerm | undefined;
  const terms: EquationTerm[] = [];
  let treatment = false;
  const scale = model.coefficient_scale;
  const cumulative = scale === "ordered_probit" || scale === "ordered_log_odds";
  for (const [term, c] of entries) {
    const role = parameterRole(model, term);
    if (role === "unverified" || (scale && !role)) return null;
    if (role === "cut_point" || role === "log_spacing") continue;
    const label = role === "treatment_contrast" ? "Treatment indicator" : role ? term : displayTerm(term);
    const item = {term, label, coef: c.estimate as number, tooltip: termTooltip(label, c)};
    if (role === "aggregate") {
      if (entries.length !== 1 || !model.aggregate_label) return null;
      scalar = item;
    } else if (role === "intercept" || (!role && INTERCEPT_TERMS.has(term.toLowerCase()))) {
      if (intercept) return null;
      intercept = item;
    } else {
      if (role === "treatment_contrast") treatment = true;
      terms.push(item);
    }
  }
  if (!intercept && !scalar && !terms.length) return null;

  const modelType = (result.model_type ?? "").toLowerCase();
  const isPanelFamily =
    modelType.includes("panel") || modelType === "did" || modelType.includes("twfe");
  const metaParts: string[] = [];
  if (result.model_type) metaParts.push(fittedLabel(result) ?? result.model_type);
  if (result.nobs !== undefined) metaParts.push(`n=${formatCount(result.nobs)}${nobsBasis(result)}`);
  if (result.r_squared != null) metaParts.push(`R²=${fmt(result.r_squared)}`);
  else if (result.pseudo_r2 != null) metaParts.push(`pseudo-R²=${fmt(result.pseudo_r2)}`);
  if (treatment || isPanelFamily) metaParts.push("entity/time fixed effects absorbed");

  let lhs: string;
  if (scalar) lhs = model.aggregate_label!;
  else if (cumulative) {
    lhs = "η";
    const cdf = scale === "ordered_probit" ? "Φ" : "logistic";
    metaParts.unshift(`P(${y} ≤ j) = ${cdf}(cut point j − η)`);
  } else if (scale === "log_count") {
    lhs = model.exposure_col ? `log(E[${y}] / ${model.exposure_col})` : `log(E[${y}])`;
  } else if (scale === "log_odds") lhs = `logit(E[${y}])`;
  else if (scale === "probit_index") lhs = `probit(E[${y}])`;
  else if (scale) return null;
  else lhs = equationLhs(result.model_type, y);

  return {
    lhs,
    scalar,
    intercept,
    terms,
    meta: metaParts.join(" · "),
  };
}

/** `model:ols_1` (per-run op id / forest opNodeId) → model_results id `ols_1`. */
function modelIdOf(node: GraphViewNode): string {
  const opId = (node as HeadSetNode).opNodeId ?? node.id;
  return opId.startsWith("model:") ? opId.slice("model:".length) : opId;
}

export function EstimatedEquationSection({ node }: { node: GraphViewNode }) {
  const { model } = useLineage();
  const resolvedContext = useResolvedNodeOperationContext();
  const contextProjectRoot = useProjectRootOptional();
  // Same fallback ladder as the rest of the drawer: context (slug routes) →
  // legacy ?project_root= query.
  const projectRoot =
    contextProjectRoot ??
    new URLSearchParams(window.location.search).get("project_root") ??
    "";
  // Owner run: the run a rerun would fork from (forest); legacy per-run
  // graphs fall back to the URL run, which owns every node it shows.
  const ownerRunId = resolvedContext?.ok
    ? resolvedContext.context.ownership.owner_run_id
    : model.runId;
  const modelId = modelIdOf(node);

  const [equation, setEquation] = useState<EstimatedEquation | null>(null);
  const [ownerResult, setOwnerResult] = useState<ModelResult | null>(null);

  useEffect(() => {
    if (!projectRoot || !ownerRunId) return undefined;
    let cancelled = false;
    setEquation(null);
    setOwnerResult(null);
    fetchRunDetail(projectRoot, ownerRunId)
      .then((detail) => {
        if (cancelled) return;
        const match = (detail.model_results ?? []).find(
          (r) => r.model_id === modelId,
        );
        setEquation(match ? buildEstimatedEquation(match, detail.y ?? "y") : null);
        setOwnerResult(match ?? null);
      })
      .catch(() => {
        /* no results, no equation — the spec section still renders */
      });
    return () => {
      cancelled = true;
    };
  }, [projectRoot, ownerRunId, modelId]);

  if (!equation) {
    if (!ownerResult?.coefficients) return null;
    return <>
      <MethodNotice model={ownerResult}/>
      <p role="note">A single fitted equation is unavailable. Check the terms and method in Tables.</p>
      <CountModelResultCard model={ownerResult}/>
    </>;
  }

  const pieces: React.ReactNode[] = [];
  const constant = equation.scalar ?? equation.intercept;
  if (constant) {
    pieces.push(
      <span key={constant.term} title={constant.tooltip}>
        {fmt(constant.coef)}
      </span>,
    );
  }
  equation.terms.forEach((t, i) => {
    const first = pieces.length === 0;
    const sign = t.coef < 0 ? "−" : "+";
    pieces.push(
      <span key={t.term} title={t.tooltip}>
        {first ? (t.coef < 0 ? "−" : "") : ` ${sign} `}
        {fmt(Math.abs(t.coef))}·{t.label}
      </span>,
    );
    void i;
  });

  return (
    <section
      aria-label={equation.scalar ? "Estimated effect" : "Estimated equation"}
      data-testid="estimated-equation-section"
      style={{ marginTop: 18 }}
    >
      <div
        className="ln-section-label"
        style={{ marginBottom: 4, fontSize: "var(--text-caption)", color: "var(--label-secondary)" }}
      >
        {equation.scalar ? "Estimated effect" : "Estimated equation"}
      </div>
      <div
        data-testid="estimated-equation"
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "var(--text-small)",
          color: "var(--label)",
          lineHeight: 1.6,
          overflowWrap: "anywhere",
        }}
      >
        {equation.lhs} = {pieces}
      </div>
      {equation.meta && (
        <div style={{ marginTop: 4, fontSize: "var(--text-caption)", color: "var(--label-tertiary)" }}>
          {equation.meta}
        </div>
      )}
      {ownerResult && <CountModelResultCard model={ownerResult}/>}
    </section>
  );
}
