//! Wald quadratic form for the jointly excluded first-stage coefficients.
use super::{INVALID, NUMERICAL_ERROR, RANK_DEFICIENT};
use std::slice;

/// # Safety
/// Supply k contiguous coefficients and a symmetric row-major k by k HC0
/// covariance. The last q coefficients are tested. The output holds one double.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_excluded_wald(
    k: usize,
    q: usize,
    coefficients: *const f64,
    covariance: *const f64,
    out: *mut f64,
) -> i32 {
    if q == 0 || q > k || coefficients.is_null() || covariance.is_null() || out.is_null() {
        return INVALID;
    }
    let Some(size) = k.checked_mul(k).filter(|&v| v <= isize::MAX as usize / 8) else {
        return INVALID;
    };
    let beta = slice::from_raw_parts(coefficients, k);
    let cov = slice::from_raw_parts(covariance, size);
    let start = k - q;
    let scales: Vec<_> = (start..k).map(|i| cov[i * k + i].sqrt()).collect();
    if scales.iter().any(|&x| !(x > 0. && x.is_finite())) {
        return RANK_DEFICIENT;
    }
    // Scale to correlations before the Cholesky rank check so changing an
    // instrument's units cannot turn a singular restriction into a valid test.
    let mut lower = vec![0.; q * q];
    let mut solution = vec![0.; q];
    for i in 0..q {
        for j in 0..=i {
            let correlation = cov[(start + i) * k + start + j] / scales[i] / scales[j];
            let pivot = correlation
                - (0..j)
                    .map(|t| lower[i * q + t] * lower[j * q + t])
                    .sum::<f64>();
            if i == j {
                if pivot <= q as f64 * f64::EPSILON || !pivot.is_finite() {
                    return RANK_DEFICIENT;
                }
                lower[i * q + j] = pivot.sqrt();
            } else {
                lower[i * q + j] = pivot / lower[j * q + j];
            }
        }
        let offset = (0..i).map(|j| lower[i * q + j] * solution[j]).sum::<f64>();
        solution[i] = (beta[start + i] / scales[i] - offset) / lower[i * q + i];
    }
    let statistic = solution.iter().map(|x| x * x).sum::<f64>();
    if !statistic.is_finite() {
        return NUMERICAL_ERROR;
    }
    *out = statistic;
    0
}
