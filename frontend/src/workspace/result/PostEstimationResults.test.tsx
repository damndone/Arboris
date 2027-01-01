import {fireEvent, render, screen, within} from '@testing-library/react';
import {describe, expect, test} from 'vitest';
import {PostEstimationFields, testRecords} from './PostEstimationResults';

const proof = Array.from({length: 400}, (_, index) => `8428454035135796445622476003710499923682${index}/62771017353866807638357894232076664161023554444640345128`);
const entry = {artifact_id: 'a', operation_id: 'iv.ar_confidence', run_id: 'r', model_run_id: 'r', workflow_step_id: 's', result: {
  contract: 'iv-ar.evidence.v1',
  model_sha256: '00079938540b9317161898f9e25e5662',
  covariance: 'robust',
  confidence_level: 0.95,
  anderson_rubin_95: {
    method: 'robust_hc0',
    critical_binary64_ratio: '6745789375439759/1125899906842624',
    lower: 0.2856424144107095,
    upper: 0.38490397973162516,
    global_certification: {status: 'certified', numerator_coefficient_bounds: proof},
  },
}} as never;

describe('post-estimation fields', () => {
  test('a person reads the finding, and the certificate stays one click away', () => {
    const {container} = render(<PostEstimationFields entry={entry} />);
    expect(screen.getByText('robust')).toBeInTheDocument();
    expect(screen.getByText('robust_hc0')).toBeInTheDocument();
    expect(screen.getByText('global certification').nextElementSibling).toHaveTextContent('certified');
    for (const hidden of ['iv-ar.evidence.v1', '00079938540b', '6745789375439759', '8428454035']) {
      expect(container.textContent).not.toContain(hidden);
    }
    const details = container.querySelector('details') as HTMLDetailsElement;
    expect(details.querySelector('pre')).toBeNull();
    details.open = true;
    fireEvent(details, new Event('toggle'));
    expect(details.querySelector('pre')?.textContent).toContain('8428454035');
  });
});

test('the saved first-stage table shows the excluded instrument and its joint test before expansion', () => {
  const result = {
    contract: 'iv-first-stage.evidence.v1', nobs: 1500, covariance: 'HC0', strength_certified: false,
    equations: [{
      dependent: 'education',
      coefficients: [
        {term: 'Intercept', role: 'intercept', estimate: 8.46345434, std_error: 0.25718102},
        {term: 'mother_educ', role: 'included_exogenous', estimate: 0.28750699, std_error: 0.02033442},
        {term: 'experience', role: 'included_exogenous', estimate: 0.00350421, std_error: 0.00510002},
        {term: 'near_college', role: 'excluded_instrument', estimate: 1.28053448, std_error: 0.08930126},
      ],
      excluded_instruments_test: {test: 'wald_chi2', df: 1, statistic: 205.62096537, p_value: 1.23963555e-46, status: 'available'},
    }],
  };
  render(<PostEstimationFields entry={{artifact_id: 'stage', operation_id: 'iv.first_stage',
    run_id: 'r', model_run_id: 'r', artifact_type: 'post_estimation', workflow_id: 'w', workflow_step_id: 's', result}} />);
  const table = screen.getByRole('table', {name: 'First-stage coefficients for education'});
  expect(within(table).getAllByRole('row')).toHaveLength(5);
  const instrument = within(table).getByRole('rowheader', {name: 'near_college'}).closest('tr')!;
  expect(Array.from(instrument.cells, cell => cell.textContent)).toEqual(['near_college', 'excluded instrument', '1.281', '0.0893']);
  expect(screen.getByText(/Wald χ²\(1\) = 205.6/)).toHaveTextContent('p-value < 0.001');
  expect(screen.getByText(/N = 1,500/)).toHaveTextContent('Instrument strength is uncertified');
});

const undetermined = {test_id: 'causal_direction:left:right', test_type: 'causal_direction', nobs: 200, statistic: null, p_value: null,
  p_value_corrected: null, method_version: 2, warnings: ['The two orders fit equally well.'],
  effect: {conclusion: 'the causal order is not determined: neither variable separates as the source', direct_edge: null, seed: 7}};
const correlation = {test_id: 'pearson_correlation:cause:effect', test_type: 'pearson_correlation', nobs: 200, statistic: 10.2,
  p_value: 0.00001, p_value_corrected: 0.00002, warnings: [], effect: {r: 0.587}};

describe('named test results', () => {
  const named = (...results: unknown[]) => ({...(entry as object), operation_id: 'test.any', result: {family: 'any', result: {results}}}) as never;

  test('an undetermined order reads as its own sentence, with no empty statistic beside it', () => {
    const {container} = render(<PostEstimationFields entry={named(undetermined)} />);
    expect(screen.getByRole('heading', {name: 'causal direction: left · right'})).toBeInTheDocument();
    expect(screen.getByText(/^the causal order is not determined/)).toBeInTheDocument();
    expect(screen.getByRole('note')).toHaveTextContent('fit equally well');
    expect(screen.getByText('Method version').nextElementSibling).toHaveTextContent('2');
    for (const absent of ['p-value', 'Statistic', 'Not reported', 'no direct edge', 'seed']) expect(container.textContent).not.toContain(absent);
  });

  test('every record shows its numbers, its group and its adjusted p-value', () => {
    render(<PostEstimationFields entry={named(correlation, {...correlation, group: 'north', group_column: 'region'})} />);
    expect(screen.getAllByText('0.587')).toHaveLength(2);
    expect(screen.getAllByText('Adjusted p-value')).toHaveLength(2);
    expect(screen.getByRole('heading', {name: /region = north/})).toBeInTheDocument();
  });

  test('a result without test records keeps its declared fields', () => {
    expect(testRecords({result: {results: [{status: 'refused', reason: 'binary'}]}})).toBeNull();
    expect(testRecords({result: {results: []}})).toBeNull();
    expect(testRecords(null)).toBeNull();
  });
});

test.each([[null, -803.9152948331941, '< 5e-324'], [5.7708567e-316, -725.8640688382604, '5.770857e-316']])(
  'a saved test has one readable probability even when the raw value is %s', (value, logged, shown) => {
    const result = {operation: 'lincom', p_value: value, log_p_value: logged, p_value_display: shown};
    const {container} = render(<PostEstimationFields entry={{result} as never} />);
    expect(screen.getByText('p value').nextElementSibling?.textContent).toBe(shown);
    expect(container.textContent).not.toContain('Not reported');
    expect(screen.queryByText('log p value')).not.toBeInTheDocument();
    expect(screen.queryByText('p value display')).not.toBeInTheDocument();
  },
);

test('an ordinary saved probability cannot be hidden by an unrelated label', () => {
  const result = {operation: 'lincom', p_value: 0.42, log_p_value: -800, p_value_display: '< 5e-324'};
  const {container} = render(<PostEstimationFields entry={{result} as never} />);
  expect(screen.getByText('p value').nextElementSibling?.textContent).toMatch(/^0\.42/);
  expect(container.textContent).not.toContain('< 5e-324');
});

test('the tested restriction keeps exact weights, labels and null values while estimates use standard precision', () => {
  const result = {operation: 'wald', constraints: [
    {terms: {Intercept: 1, hours_worked: 1.0000123, p_value: -0.0025}, value: 69.067},
    {terms: {distance: '36028797018964003'}, value: '288230376151712442'},
  ], statistic: 4.04638927059294, p_value: 0.0489199973176089};
  render(<PostEstimationFields entry={{result} as never} />);
  const restriction = screen.getByText('constraints').nextElementSibling;
  for (const phrase of ['hours_worked: 1.0000123','p_value: -0.0025','69.067','36028797018964003','288230376151712442']) {
    expect(restriction).toHaveTextContent(phrase);
  }
  expect(screen.getByText('statistic').nextElementSibling?.textContent).toBe('4.046');
  expect(screen.getByText('p value').nextElementSibling?.textContent).toBe('0.049');
});

test('a linear combination preserves the submitted constant and weight', () => {
  const result = {operation: 'lincom', terms: {travel_time: 0.916667}, constant: -1351.125};
  render(<PostEstimationFields entry={{result} as never} />);
  expect(screen.getByText('constant').nextElementSibling?.textContent).toBe('-1351.125');
  expect(screen.getByText('terms').nextElementSibling).toHaveTextContent('travel_time: 0.916667');
});

test('long coefficient lists keep parameter names and exact input weights', () => {
  const terms = Object.fromEntries(Array.from({length: 24}, (_, i) => [`measure_${i}`, .00123456]));
  terms.household_id = -1.01234567;
  const result = {operation: 'lincom', terms};
  render(<PostEstimationFields entry={{result} as never} />);
  expect(screen.getByText('household_id').nextElementSibling?.textContent).toBe('-1.01234567');
  expect(screen.getByText('measure_23').nextElementSibling?.textContent).toBe('0.00123456');
});
