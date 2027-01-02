import { useState } from "react";
import { formatInterval, intervalBounds, intervalLabel } from "../format/numbers";
import { EventIntervals } from "./EventIntervals";

export interface DIDDiagnostics {
  att: { estimate: number; std_error: number; pvalue: number; ci: [number, number];
    spec: string; covariance: string };
  event_study: { applicable: boolean; message?: string; event_time: number[];
    coef: (number | null)[]; se: (number | null)[]; ci_lower: (number | null)[];
    ci_upper: (number | null)[]; ref_period: number; confidence_level?: number;
    nobs?: number; excluded_controls?: string[] };
  parallel_trends: { test: string; statistic: number | null; pvalue: number | null;
    n_pre_leads: number; verdict: "not_rejected" | "rejected" | "unavailable"; message: string;
    statistic_definition?: "wald_over_q" | "wald_chi_square";
    df_num?: number; df_den?: number | null; distribution?: "F" | "chi2" };
  goodman_bacon: { applicable: boolean; message?: string;
    components: { type: string; weight: number; estimate: number }[];
    weighted_avg: number | null; forbidden_weight: number | null };
  spec: { entity: string; time: string; cohort: string; n_treated_units: number;
    n_never_treated: number; staggered: boolean; mode: string };
  interpretation_restriction?: string;
}

const f = (v: number | null, d = 3) => (v == null ? "—" : v.toFixed(d));

export function DIDDiagnosticsCard({ diagnostics }: { diagnostics: DIDDiagnostics | undefined }) {
  const [open, setOpen] = useState(false);
  const d = diagnostics;
  if (!d) return null;
  const es = d.event_study;
  const esOk = es.applicable !== false && es.event_time.length > 0;
  const limits = es.event_time.map((_, i) => es.ci_lower?.length === es.event_time.length && es.ci_upper?.length === es.event_time.length
    ? intervalBounds([es.ci_lower[i], es.ci_upper[i]]) : null);
  const baconOk = d.goodman_bacon.applicable !== false && Number.isFinite(d.goodman_bacon.weighted_avg)
    && Number.isFinite(d.goodman_bacon.forbidden_weight) && d.goodman_bacon.components.length > 0;
  const ptColor = d.parallel_trends.verdict === "unavailable" ? "var(--label-secondary)"
    : d.parallel_trends.verdict === "not_rejected" ? "var(--status-holds-fg)" : "var(--status-fails-fg)";
  const ptText = d.parallel_trends.verdict === "unavailable" ? "not testable"
    : d.parallel_trends.verdict === "not_rejected" ? "not rejected" : "rejected";
  const pt = d.parallel_trends;
  const statisticLabel = pt.distribution === "chi2"
    ? pt.statistic_definition === "wald_chi_square" ? `χ²(${pt.df_num})` : "Stored statistic (legacy definition)"
    : `F(${pt.df_num}${pt.df_den ? `, ${pt.df_den}` : ""})`;
  return (
    <section className="ios-card did-diagnostics" aria-label="did-diagnostics">
      <div className="ios-card-title">DID diagnostics</div>
      <div>
        <span>ATT</span>{" "}
        <strong style={{ fontSize: "var(--text-title)" }}>{d.att.estimate.toFixed(2)}</strong>{" "}
        <span>SE {d.att.std_error.toFixed(2)} · p {d.att.pvalue.toFixed(3)} · 95%CI
          [{d.att.ci[0].toFixed(2)}, {d.att.ci[1].toFixed(2)}]</span>
      </div>

      <div>
        <span>Event study</span>{" "}
        {esOk && es.excluded_controls?.length ? (
          <p className="ios-hint">Unadjusted · omitted {es.excluded_controls.join(", ")} · {es.nobs} observations</p>
        ) : null}
        {esOk ? <EventIntervals name="did-event-study-chart" times={es.event_time} estimates={es.coef}
          pointwise={limits} level={es.confidence_level ?? .95}/>
              : <span aria-label="did-event-study-skipped">Event study not identified (a single treatment period, or no reference period)</span>}
      </div>

      <div>
        Parallel trends <span style={{ color: ptColor }}>{ptText}</span>
        {d.parallel_trends.pvalue != null && (
          <> ({d.parallel_trends.statistic != null && d.parallel_trends.df_num != null
            ? `${statisticLabel} = ${d.parallel_trends.statistic.toFixed(2)}, `
            : ""}p={d.parallel_trends.pvalue.toFixed(3)})</>
        )}
      </div>

      <p>{d.parallel_trends.message}</p>

      <div>
        Goodman-Bacon{" "}
        {baconOk && d.goodman_bacon.forbidden_weight != null && d.goodman_bacon.weighted_avg != null
          ? <>Forbidden-comparison weight {(d.goodman_bacon.forbidden_weight * 100).toFixed(0)}% · weighted mean {d.goodman_bacon.weighted_avg.toFixed(2)}</>
          : <span>unavailable{d.goodman_bacon.applicable === false && d.goodman_bacon.message ? ` · ${d.goodman_bacon.message}` : ""}</span>}
      </div>

      <button onClick={() => setOpen((v) => !v)}>{open ? "▾ Collapse" : "▸ Expand full data"}</button>

      {open && (
        <div>
          {esOk && (
            <table aria-label="did-event-study-table">
              <thead><tr><th>event_time</th><th>coef</th><th>se</th><th>{intervalLabel(es)}</th></tr></thead>
              <tbody>
                {d.event_study.event_time.map((k, i) => (
                  <tr key={k}>
                    <td>{k}</td><td>{f(d.event_study.coef[i])}</td>
                    <td>{f(d.event_study.se[i])}</td>
                    <td>{limits[i] ? formatInterval(...limits[i]) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {baconOk && (
            <table aria-label="did-bacon-table">
              <thead><tr><th>Comparison</th><th>Weight</th><th>Estimate</th></tr></thead>
              <tbody>
                {d.goodman_bacon.components.map((c, i) => (
                  <tr key={i}><td>{c.type}</td><td>{c.weight.toFixed(2)}</td>
                    <td>{c.estimate.toFixed(2)}</td></tr>
                ))}
              </tbody>
            </table>
          )}
          <div>Spec: entity={d.spec.entity} · time={d.spec.time} · treated units
            {d.spec.n_treated_units} · never treated {d.spec.n_never_treated} · staggered
            {d.spec.staggered ? "yes" : "no"}</div>
          {d.interpretation_restriction && (
            <div role="note" style={{ borderLeft: "3px solid var(--status-caution-fg)", paddingLeft: 8 }}>
              ⚠ {d.interpretation_restriction}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
