import {fireEvent, render, screen, within} from '@testing-library/react';
import {describe, expect, test} from 'vitest';
import {PostEstimationFields} from './PostEstimationResults';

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
