import { useState } from "react";
import { formatInterval, intervalBounds } from "../format/numbers";
import { EventIntervals } from "./EventIntervals";

interface CSAggCommon {
  overall: number | null;
  overall_se: number | null;
  overall_pointwise_ci?: number[];
  overall_uniform_band?: number[];
}

interface CSSimpleAgg extends CSAggCommon {
  label_kind: string;
  label: number[];
  estimate: number[];
  se: (number | null)[];
}

interface CSDynamicAgg extends CSAggCommon {
  label_kind: "event_time";
  event_time: number[];
  estimate: number[];
  se: (number | null)[];
  pointwise_ci: (number[] | null)[];
  uniform_band: (number[] | null)[];
  uniform_crit: number | null;
}

interface CSLabelAgg extends CSAggCommon {
  label_kind: string;
  label: number[];
  estimate: number[];
  se: (number | null)[];
  pointwise_ci: (number[] | null)[];
  uniform_band: (number[] | null)[];
  uniform_crit: number | null;
}

interface HonestRow {
  // rm rows use `Mbar`; sd rows use `M`. A degenerate (nan, nan) CI is
  // sanitized to JSON null by the backend (_json_safe); `f` renders null as "—".
  Mbar?: number;
  M?: number;
  lb: number | null;
  ub: number | null;
}

interface HonestTrack {
  status: "ok" | "degraded" | "not_available";
  sensitivity_base_period?: string;
  reason: string | null;
  notice?: string;
  num_pre?: number;
  num_post?: number;
  mbar_grid?: number[];
  m_grid?: number[];
  scale?: number;
  method?: string;
  post_average?: { results: HonestRow[]; breakdown: number | null };
  per_event_time?: {
    event_time: number;
    results: HonestRow[];
    breakdown: number | null;
  }[];
}

interface HonestDidBlock {
  rm: HonestTrack;
  sd: HonestTrack;
}

export interface CSDiagnostics {
  att_gt: {
    g: number;
    t: number;
    event_time: number;
    att: number | null;
    se: number | null;
    n_treated: number;
    n_control: number;
    valid: boolean;
    warning: string | null;
  }[];
  aggregations: {
    simple: CSSimpleAgg;
    dynamic: CSDynamicAgg;
    group: CSLabelAgg;
    calendar: CSLabelAgg;
  };
  diagnostics: {
    overlap: { ps_min: number | null; ps_max: number | null };
    omitted_cells: any[];
    sample_spec: Record<string, any>;
  };
  honest_did?: HonestDidBlock;
  warnings: string[];
  metadata: {
    // V1.5.8: present as "sun_abraham" on the Sun-Abraham (sa_did) artifact;
    // absent (or another value) on the Callaway-Sant'Anna (cs_did) artifact.
    // Drives the estimator-aware card heading so an SA run is not mislabeled CS.
    estimator?: string;
    control_group: string;
    est_method: string;
    base_period: string;
    sensitivity_base_period?: string;
    anticipation: number;
    covariates: string[];
    cluster_var: string | null;
    cluster_level?: string;
    n_clusters?: number;
    n_units: number;
    n_cohorts: number;
    n_valid_cells: number;
    n_cells: number;
    B: number;
    alpha: number;
    seed: number;
    confidence_level: number;
    band_type: string | null;
    inference_status?: "unavailable" | "partial";
  };
}

export type CSDiagnosticsData =
  | CSDiagnostics
  | { available: false; error: string };

const f = (v: number | null | undefined, d = 3) =>
  v == null ? "—" : v.toFixed(d);

// V1.5.8: Sun-Abraham (sa_did) reuses this card but is a DIFFERENT estimator —
// the heading must say so, not silently read "Callaway-Sant'Anna".
const isSunAbraham = (estimator: string | undefined): boolean =>
  estimator === "sun_abraham";
const cardTitle = (estimator: string | undefined): string =>
  isSunAbraham(estimator)
    ? "Sun-Abraham (interaction-weighted) DID"
    : "Callaway-Sant'Anna DID";

function LabelTable({
  caption,
  ariaLabel,
  labelHeader,
  labels,
  estimate,
  se,
  band,
}: {
  caption: string;
  ariaLabel: string;
  labelHeader: string;
  labels: number[];
  estimate: number[];
  se: (number | null)[];
  band: (number[] | null)[];
}) {
  if (!labels.length) return null;
  return (
    <table aria-label={ariaLabel}>
      <caption>{caption}</caption>
      <thead>
        <tr>
          <th>{labelHeader}</th>
          <th>Estimate</th>
          <th>SE</th>
          <th>Uniform band</th>
        </tr>
      </thead>
      <tbody>
        {labels.map((k, i) => {
          const bounds = band?.length === labels.length && intervalBounds(band[i]);
          return <tr key={k}>
            <td>{k}</td>
            <td>{f(estimate[i])}</td>
            <td>{f(se[i])}</td>
            <td>{bounds ? formatInterval(...bounds) : "—"}</td>
          </tr>;
        })}
      </tbody>
    </table>
  );
}

function HonestDidSensitivityTable({
  caption,
  ariaLabel,
  results,
  breakdown,
  paramKey,
  paramLabel,
}: {
  caption: string;
  ariaLabel: string;
  results: HonestRow[];
  breakdown: number | null;
  paramKey: "Mbar" | "M";
  paramLabel: string;
}) {
  return (
    <div>
      <table aria-label={ariaLabel}>
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th>{paramLabel}</th>
            <th>Lower</th>
            <th>Upper</th>
          </tr>
        </thead>
        <tbody>
          {results.map((r, i) => (
            <tr key={i}>
              <td>{f(r[paramKey], 2)}</td>
              <td>{f(r.lb, 2)}</td>
              <td>{f(r.ub, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div>
        Breakdown {paramLabel}:{" "}
        {breakdown == null ? "No breakdown (always contains 0)" : f(breakdown, 2)}
      </div>
    </div>
  );
}

function HonestTrackPanel({
  track,
  kind,
}: {
  track: HonestTrack;
  kind: "rm" | "sd";
}) {
  if (track.status === "not_available") {
    return (
      <div aria-label={`cs-honest-did-${kind}-unavailable`} className="ios-warning">
        {track.reason}
      </div>
    );
  }
  if (track.status === "degraded") {
    return (
      <div aria-label={`cs-honest-did-${kind}-degraded`} className="ios-warning">
        {track.reason}
      </div>
    );
  }
  const paramKey = kind === "rm" ? "Mbar" : "M";
  const paramLabel = kind === "rm" ? "M̄" : "M";
  const heading =
    kind === "rm"
      ? "Relative magnitude restriction (ΔRM, Rambachan-Roth)"
      : "Smoothness restriction (ΔSD) — FLCI fixed-length CI";
  const microcopy =
    kind === "rm"
      ? "The point estimate does not move; a larger M̄ means a weaker parallel-trends assumption. The breakdown M̄ is the largest relative magnitude at which the effect is still significant (CI excludes 0)."
      : "A smoothness restriction (ΔSD) on second differences, reported as an FLCI (fixed-length confidence interval). A larger M is a looser restriction.";
  return (
    <section aria-label={`cs-honest-did-${kind}-panel`}>
      <div className="ios-card-title">{heading}</div>
      <div>{microcopy}</div>
      {track.post_average && (
        <HonestDidSensitivityTable
          caption="Post-treatment average"
          ariaLabel={`cs-honest-did-${kind}-post-average`}
          results={track.post_average.results}
          breakdown={track.post_average.breakdown}
          paramKey={paramKey}
          paramLabel={paramLabel}
        />
      )}
      {(track.per_event_time ?? []).map((pet) => (
        <HonestDidSensitivityTable
          key={pet.event_time}
          caption={`Event time ${pet.event_time}`}
          ariaLabel={`cs-honest-did-${kind}-event-${pet.event_time}`}
          results={pet.results}
          breakdown={pet.breakdown}
          paramKey={paramKey}
          paramLabel={paramLabel}
        />
      ))}
    </section>
  );
}

function HonestDidPanel({ honest, metadata }: { honest: HonestDidBlock; metadata: CSDiagnostics["metadata"] }) {
  const reference = honest.rm.sensitivity_base_period ?? metadata.sensitivity_base_period;
  const shared = honest.rm.status === "not_available" && honest.sd.status === "not_available"
    && honest.rm.reason === honest.sd.reason && honest.rm.notice === honest.sd.notice && honest.rm.notice;
  return (
    <section aria-label="cs-honest-did-panel">
      <div className="ios-card-title">honest-DID sensitivity (Rambachan-Roth)</div>
      {shared ? <div className="ios-warning">{shared}</div> : <>
        {reference === "universal" && metadata.base_period !== "universal" && (
          <div>Sensitivity uses one reference period, the period before treatment.</div>
        )}
        <HonestTrackPanel track={honest.rm} kind="rm" />
        <HonestTrackPanel track={honest.sd} kind="sd" />
      </>}
    </section>
  );
}

export function CSDiagnosticsCard({
  diagnostics,
}: {
  diagnostics: CSDiagnosticsData | undefined;
}) {
  const [open, setOpen] = useState(false);
  if (!diagnostics) return null;

  if ("available" in diagnostics && diagnostics.available === false) {
    return (
      <section className="ios-card cs-diagnostics" aria-label="cs-diagnostics">
        <div className="ios-card-title">Callaway-Sant'Anna diagnostics unavailable</div>
        <div className="ios-warning">{diagnostics.error}</div>
      </section>
    );
  }

  const d = diagnostics as CSDiagnostics;
  const agg = d.aggregations;
  // Defensive: a truthy-but-incomplete artifact (e.g. a degraded write that kept
  // `available` unset but dropped aggregation keys) would otherwise throw when we
  // dereference agg.dynamic.event_time below. Render a small fallback instead.
  if (!agg || !agg.simple || !agg.dynamic || !agg.group || !agg.calendar) {
    return (
      <section className="ios-card cs-diagnostics" aria-label="cs-diagnostics">
        <div className="ios-card-title">{cardTitle(d.metadata?.estimator)}</div>
        <div className="ios-warning">Incomplete result</div>
      </section>
    );
  }
  const dyn = agg.dynamic;
  const esOk = dyn.event_time.length > 0;
  const band = intervalBounds(agg.simple.overall_uniform_band);
  const m = d.metadata;
  const omittedCount = d.diagnostics?.omitted_cells?.length ?? 0;

  return (
    <section className="ios-card cs-diagnostics" aria-label="cs-diagnostics">
      <div className="ios-card-title">{cardTitle(m.estimator)}</div>

      <div>
        <span>Overall ATT</span>{" "}
        <strong style={{ fontSize: "var(--text-title)" }}>{f(agg.simple.overall, 2)}</strong>{" "}
        <span>SE {f(agg.simple.overall_se, 2)}</span>
        {band && band.length === 2 && (
          <span>
            {" "}
            · uniform band [{f(band[0], 2)}, {f(band[1], 2)}]
          </span>
        )}
      </div>

      <div>
        <span>Event study (dynamic)</span>{" "}
        {esOk ? (
          <EventIntervals name="cs-event-study-chart" times={dyn.event_time} estimates={dyn.estimate}
            pointwise={dyn.pointwise_ci} simultaneous={dyn.uniform_band} level={m.confidence_level}/>
        ) : (
          <span aria-label="cs-event-study-skipped">Event study unavailable</span>
        )}
      </div>

      {d.warnings.length > 0 && (
        <ul aria-label="cs-warnings">
          {d.warnings.map((w, i) => (
            <li key={i} className="ios-warning">
              ⚠ {w}
            </li>
          ))}
        </ul>
      )}

      <button onClick={() => setOpen((v) => !v)}>
        {open ? "▾ Collapse" : "▸ Expand full data"}
      </button>

      {open && (
        <div>
          <LabelTable
            caption="By cohort (group)"
            ariaLabel="cs-group-table"
            labelHeader="Cohort"
            labels={agg.group.label}
            estimate={agg.group.estimate}
            se={agg.group.se}
            band={agg.group.uniform_band}
          />
          <LabelTable
            caption="By calendar period"
            ariaLabel="cs-calendar-table"
            labelHeader="Period"
            labels={agg.calendar.label}
            estimate={agg.calendar.estimate}
            se={agg.calendar.se}
            band={agg.calendar.uniform_band}
          />
          <div>
            Spec: method={m.est_method} · control group={m.control_group} · base period=
            {m.base_period} · units {m.n_units} · cohorts {m.n_cohorts} · valid cells
            {m.n_valid_cells}/{m.n_cells} · omitted cells {omittedCount}
            {m.band_type && <> · confidence {Number((m.confidence_level * 100).toPrecision(12))}% · band type {m.band_type}</>}
          </div>
          {m.cluster_level && (
            <div aria-label="cs-cluster-level">
              Cluster level:{" "}
              {m.cluster_level === "entity"
                ? "Entity"
                : `${m.cluster_level} · ${m.n_clusters ?? "?"} clusters`}
              {m.inference_status !== "unavailable" && " (cluster-robust SE)"}
            </div>
          )}
        </div>
      )}

      {d.honest_did && <HonestDidPanel honest={d.honest_did} metadata={m} />}
    </section>
  );
}
