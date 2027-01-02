import { Fragment, useMemo, useState } from "react";
import { formatCount, formatPValue } from "../../format/numbers";
import { ResultSection, useFirst } from "./ResultSection";
import { groupEvidence, parseEvidenceId, type EvidenceGroup } from "./evidenceGroups";
import { evidenceEffectValue, evidenceTestLabel, fmt, isRecord, type StatisticalEvidencePacket, type StatisticalEvidenceResult } from "./tableViewData";

const FIRST_ROWS = 10;
const EFFECT_SYMBOLS: Record<string, string> = { cohens_d: "d", eta_squared: "η²", omega_squared: "ω²" };

const p = (value: number | null | undefined) => (value == null ? "—" : formatPValue(value));

const probability = (row?: Pick<StatisticalEvidenceResult, "p_value" | "p_value_display"> | null) =>
  row?.p_value_display ?? p(row?.p_value);

function effectText(result: StatisticalEvidenceResult | null): string {
  const value = evidenceEffectValue(result?.effect_size);
  if (value === "—" || !isRecord(result?.effect_size)) return value;
  const symbol = EFFECT_SYMBOLS[String(result?.effect_size.effect_size_name)];
  return symbol ? `${symbol} = ${value}` : value;
}

const isPair = (result: StatisticalEvidenceResult) => Boolean(parseEvidenceId(result)?.pair);

function overallFirst(results: readonly StatisticalEvidenceResult[]): StatisticalEvidenceResult[] {
  return [...results.filter((result) => !isPair(result)), ...results.filter(isPair)];
}

function ResultRows({ results }: { results: readonly StatisticalEvidenceResult[] }) {
  const reasons = new Set(results.flatMap(row => [
    row.inference_unavailable_reason,
    ...(row.comparisons?.map(pair => pair.inference_unavailable_reason) ?? []),
  ]).filter(Boolean));
  return (
    <table className="rs-table">
      {reasons.size > 0 && <caption><span role="note">{Array.from(reasons).join(" ")}</span></caption>}
      <thead>
        <tr><th>Test</th><th>N</th><th>Statistic</th><th>p</th><th>Adjusted p</th><th>Effect size</th><th className="rs-text">Source</th></tr>
      </thead>
      <tbody>
        {results.map((result, index) => {
          const pair = parseEvidenceId(result)?.pair;
          return (
            <tr key={result.test_id ?? `${result.test_type}-${index}`}>
              <th scope="row">{evidenceTestLabel(result.test_type)}{pair ? ` · ${pair[0]} vs ${pair[1]}` : ""}</th>
              <td>{formatCount(result.nobs)}</td>
              <td>{result.statistic == null ? "—" : fmt(result.statistic)}</td>
              <td>{probability(result)}</td>
              <td title={result.correction_method}>{result.p_value_corrected_display ?? p(result.p_value_corrected)}</td>
              <td>{effectText(result)}</td>
              <td className="rs-text rs-source">{result.source_id ?? result.test_id ?? "—"}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function Comparisons({ result }: { result: StatisticalEvidenceResult }) {
  if (!result.comparisons?.length) return null;
  return (
    <table className="rs-table">
      <thead>
        <tr><th>Pair{result.correction ? ` (${result.correction})` : ""}</th><th>Mean difference</th><th>95% CI</th><th>p</th></tr>
      </thead>
      <tbody>
        {result.comparisons.map((pair) => (
          <tr key={`${pair.group1}:${pair.group2}`}>
            <th scope="row">{pair.group1} vs {pair.group2}</th>
            <td>{pair.mean_difference == null ? "—" : fmt(pair.mean_difference)}</td>
            <td>{pair.ci_low == null || pair.ci_high == null ? "—" : `[${fmt(pair.ci_low)}, ${fmt(pair.ci_high)}]`}</td>
            <td>{probability(pair)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function GroupRow({ group, startOpen }: { group: EvidenceGroup; startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen);
  const name = `${group.outcome} by ${group.by}`;
  return (
    <Fragment>
      <tr data-open={open || undefined}>
        <th scope="row">
          <button type="button" className="rs-card__toggle" aria-expanded={open} aria-label={`All tests of ${name}`} onClick={() => setOpen(!open)}>
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m6 4 4 4-4 4" /></svg>
            {group.outcome}
          </button>
        </th>
        <td className="rs-text">{group.by}</td>
        <td>{formatCount((group.main ?? group.results[0]).nobs)}</td>
        <td>{effectText(group.main)}</td>
        <td>{probability(group.main)}</td>
        <td>{group.main?.p_value_corrected_display ?? p(group.main?.p_value_corrected)}</td>
        <td>{probability(group.levene)}</td>
        <td>{probability(group.shapiro)}</td>
      </tr>
      {open && (
        <tr className="rs-table__detail">
          <td colSpan={8}>
            <div className="rs-table__inner" role="region" tabIndex={0} aria-label={`Tests of ${name}`}>
              <ResultRows results={overallFirst(group.results)} />
              {group.results.map((result, index) => <Comparisons key={result.test_id ?? index} result={result} />)}
            </div>
          </td>
        </tr>
      )}
    </Fragment>
  );
}

/** A run can record hundreds of tests, so each outcome and grouping takes one
 *  row; opening it shows every recorded result behind that row. */
export function StatisticalEvidenceTable({ packet, id }: { packet: StatisticalEvidencePacket; id?: string }) {
  const { groups, other } = useMemo(() => groupEvidence(packet.results), [packet]);
  const outcomes = useMemo(() => [...new Set(groups.map((group) => group.outcome))], [groups]);
  const [outcome, setOutcome] = useState("");
  const { shown, more } = useFirst(outcome ? groups.filter((group) => group.outcome === outcome) : groups, FIRST_ROWS);
  if (packet.results.length === 0) return null;
  return (
    <ResultSection
      id={id}
      testId="table-view-statistical-evidence"
      title="Statistical tests"
      count={packet.results.length}
      hint={["Each row is one outcome compared across the groups of one variable. Open a row for every test behind it.", packet.multiple_comparison_policy].filter(Boolean).join(" ")}
      actions={outcomes.length > 1 && (
        <select aria-label="Outcome" value={outcome} onChange={(event) => setOutcome(event.target.value)}>
          <option value="">All outcomes</option>
          {outcomes.map((name) => <option key={name} value={name}>{name}</option>)}
        </select>
      )}
    >
      <div className="wb-result-table-scroll rs-evidence" data-testid="table-view-statistical-evidence-scroll" tabIndex={0} aria-label="Statistical evidence scroll region">
        {groups.length > 0 && (
          <table className="rs-table">
            <thead>
              <tr>
                <th>Outcome</th><th className="rs-text">Grouped by</th><th>N</th><th>Effect size</th><th>p</th><th>Adjusted p</th>
                <th title="Levene test">Equal variances p</th><th title="Shapiro-Wilk test">Normality p</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((group) => <GroupRow key={group.key} group={group} startOpen={groups.length === 1} />)}
            </tbody>
          </table>
        )}
        {other.length > 0 && <ResultRows results={other} />}
      </div>
      {more}
    </ResultSection>
  );
}
