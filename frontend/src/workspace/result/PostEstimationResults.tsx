import {useState} from 'react';
import type {PostEstimationResult} from '../../api';
import {formatEstimate, formatPValue, reportedProbability} from '../../format/numbers';
import './modelResult.css';

/** Identifiers and hashes: they say which result this is, not what it found. */
const IDENTIFIER = /(?:^|_)(?:id|sha256|digest|fingerprint|schema|version|contract)$|^model_type$/;
/** An exact fraction such as a certified bound: right for checking, unreadable as a number. */
const EXACT_FRACTION = /^-?\d{8,}\/\d+$/;
/** Longer than this is a record to inspect on request, not a value to read. */
const READABLE_CHARS = 240;

function visibleEntries(value: object) {
  const row = value as Record<string, unknown>;
  if (!('p_value_display' in row) || !('p_value' in row)) return Object.entries(row);
  return Object.entries({...row, p_value: reportedProbability(row)})
    .filter(([key]) => key !== 'log_p_value' && key !== 'p_value_display');
}

const restriction = (key: string) => ['terms', 'constraints', 'constant'].includes(key);

function valueText(key: string, value: unknown, exact = restriction(key)): string {
  if (value === null || value === undefined) return 'Not reported';
  if (typeof value === 'number') {
    if (exact) return String(value);
    return /p_value$/.test(key) ? formatPValue(value) : formatEstimate(value);
  }
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.map(item => valueText(key, item, exact)).join(', ');
  if (typeof value === 'object') {
    const entries = exact ? Object.entries(value) : visibleEntries(value);
    return entries.map(([field, item]) => `${exact ? field : label(field)}: ${valueText(field, item, exact || restriction(field))}`).join('; ');
  }
  return String(value);
}

const label = (key: string) => key.replace(/_/g, ' ');

interface Row {key: string; label: string; value: string}
interface Group {label: string; rows: Row[]}

/** What a person reads first; everything else stays one click away and is never dropped. */
export function readableFields(result: Record<string, unknown>): {rows: Row[]; groups: Group[]} {
  const rows: Row[] = [];
  const groups: Group[] = [];
  const place = (key: string, value: unknown, into: Row[]) => {
    if (IDENTIFIER.test(key) || (typeof value === 'string' && EXACT_FRACTION.test(value))) return;
    const text = valueText(key, value);
    if (text.length > READABLE_CHARS) {
      const status = value && typeof value === 'object' && 'status' in value ? (value as {status: unknown}).status : null;
      if (typeof status === 'string') into.push({key, label: label(key), value: status});
      return;
    }
    into.push({key, label: label(key), value: text});
  };
  for (const [key, value] of visibleEntries(result)) {
    if (value && typeof value === 'object' && !Array.isArray(value) && valueText(key, value).length > READABLE_CHARS) {
      const inner: Row[] = [];
      if (restriction(key)) {
        for (const [field, item] of Object.entries(value)) {
          inner.push({key: field, label: field, value: valueText(field, item, true)});
        }
      } else {
        for (const [field, item] of visibleEntries(value)) place(field, item, inner);
      }
      groups.push({label: label(key), rows: inner});
    } else {
      place(key, value, rows);
    }
  }
  return {rows, groups};
}

/** Rendered only once opened: one certificate can run to hundreds of kilobytes. */
export function TechnicalDetails({label: title, value}: {label: string; value: unknown}) {
  const [open, setOpen] = useState(false);
  return (
    <details className="ws-result-technical" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open && <pre>{JSON.stringify(value, null, 2)}</pre>}
    </details>
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

type TestRecord = Record<string, unknown> & {test_id: string};

/** The records of a named statistical test, or null for any other result. */
export function testRecords(result: unknown): TestRecord[] | null {
  const inner = isRecord(result) && isRecord(result.result) ? result.result : result;
  const records = isRecord(inner) && Array.isArray(inner.results) ? inner.results : [];
  return records.length > 0 && records.every(record => isRecord(record) && typeof record.test_id === 'string')
    ? records as TestRecord[] : null;
}

const TEST_FACTS = [['nobs', 'N'], ['statistic', 'Statistic'], ['degrees_of_freedom', 'Degrees of freedom'],
  ['p_value', 'p-value'], ['p_value_corrected', 'Adjusted p-value'], ['method_version', 'Method version']] as const;

function testFacts(record: TestRecord, effect: Record<string, unknown>): Row[] {
  const facts = TEST_FACTS.filter(([key]) => record[key] != null)
    .map(([key, title]) => ({key, label: title, value: valueText(key === 'p_value_corrected' ? 'p_value' : key, record[key])}));
  return effect.conclusion ? facts : [...facts, ...readableFields(effect).rows];
}

/** Each test's finding: its own sentence when it wrote one, otherwise its numbers. */
export function TestResults({records}: {records: TestRecord[]}) {
  return <>{records.map((record, index) => {
    const effect = [record.effect, record.effect_size].find(isRecord) ?? {};
    const warnings = Array.isArray(record.warnings) ? record.warnings : [];
    const variables = record.test_id.split(':').slice(1).join(' · ');
    const group = record.group_column ? ` (${record.group_column} = ${record.group})` : '';
    return <section key={index} className="ws-test-result">
      <h4>{`${label(String(record.test_type))}: ${variables}${group}`}</h4>
      {typeof effect.conclusion === 'string' && <p>{effect.conclusion}</p>}
      {warnings.map(warning => <p key={String(warning)} role="note">{String(warning)}</p>)}
      <Facts items={testFacts(record, effect)} />
    </section>;
  })}</>;
}

function Facts({items}: {items: Row[]}) {
  return (
    <dl className="ws-facts">
      {items.map(row => <div key={row.key} data-long={row.value.length > 32 || undefined}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}
    </dl>
  );
}

function FirstStageTables({result}: {result: Record<string, unknown>}) {
  const equations = Array.isArray(result.equations) ? result.equations.filter(isRecord) : [];
  return <>
    {equations.map(equation => {
      const dependent = String(equation.dependent);
      const rows = Array.isArray(equation.coefficients) ? equation.coefficients.filter(isRecord) : [];
      const test = isRecord(equation.excluded_instruments_test) ? equation.excluded_instruments_test : {};
      return <section key={dependent}>
        <h4>First stage for {dependent}</h4>
        <div className="ws-result__table-scroll">
          <table className="ws-result__table" aria-label={`First-stage coefficients for ${dependent}`}>
            <thead><tr><th scope="col">Term</th><th scope="col">Role</th><th scope="col">Estimate</th>
              <th scope="col">Robust SE (HC0)</th></tr></thead>
            <tbody>{rows.map(row => <tr key={String(row.term)}>
              <th scope="row">{String(row.term)}</th><td>{label(String(row.role))}</td>
              <td>{valueText('estimate', row.estimate)}</td><td>{valueText('std_error', row.std_error)}</td>
            </tr>)}</tbody>
          </table>
        </div>
        <p>{test.status === 'available'
          ? `Excluded instruments: Wald χ²(${test.df}) = ${valueText('statistic', test.statistic)}, p-value ${formatPValue(typeof test.p_value === 'number' ? test.p_value : null)}`
          : 'The joint Wald test of the excluded instruments is unavailable.'}</p>
      </section>;
    })}
    <p>N = {valueText('nobs', result.nobs)}. {result.strength_certified === false && 'Instrument strength is uncertified.'}</p>
  </>;
}

export function PostEstimationFields({entry}: {entry: PostEstimationResult}) {
  if (entry.result.contract === 'iv-first-stage.evidence.v1') {
    return <><FirstStageTables result={entry.result} /><TechnicalDetails label="Technical details" value={entry} /></>;
  }
  const tests = testRecords(entry.result);
  if (tests) return <><TestResults records={tests} /><TechnicalDetails label="Technical details" value={entry} /></>;
  const {rows, groups} = readableFields(entry.result);
  return (
    <>
      {rows.length > 0 && <Facts items={rows} />}
      {groups.map(group => (
        <section key={group.label}>
          <h4>{group.label}</h4>
          <Facts items={group.rows} />
        </section>
      ))}
      <TechnicalDetails label="Technical details" value={entry} />
    </>
  );
}

export function modelTests(entries: PostEstimationResult[], runId: string, modelId: string) {
  return entries.filter(entry => entry.model_run_id === runId && entry.result.model_id === modelId);
}
export function PostEstimationResults({entries}: {entries: PostEstimationResult[]}) {
  if (entries.length === 0) return <div aria-label="Saved model tests"><p>No saved tests for this model yet.</p></div>;
  return (
    <div aria-label="Saved model tests">
      {entries.map((entry) => (
        <article key={`${entry.run_id}:${entry.artifact_id}`}>
          <h3>{entry.title ?? entry.operation_id.replace(/^postestimation\./, '').replace(/[._]/g, ' ')}</h3>
          <PostEstimationFields entry={entry} />
        </article>
      ))}
    </div>
  );
}
