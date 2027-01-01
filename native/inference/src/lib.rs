//! Sum-score sandwich covariance. All matrices are row-major.
mod cluster;
use std::collections::BTreeMap;
use std::slice;

const INVALID: i32 = 1;
const LEVERAGE: i32 = 2;
const CLUSTERS: i32 = 3;
const TIME: i32 = 4;
const NONFINITE: i32 = 5;

#[no_mangle]
pub extern "C" fn arboris_inference_abi() -> u32 {
    1
}

fn outer(matrix: &mut [f64], left: &[f64], right: &[f64], scale: f64) {
    for (row, x) in matrix.chunks_exact_mut(right.len()).zip(left) {
        for (cell, y) in row.iter_mut().zip(right) {
            *cell += x * y * scale;
        }
    }
}

fn hc_scale(n: usize, k: usize, method: u32) -> f64 {
    if method == 1 {
        n as f64 / (n - k) as f64
    } else {
        1.
    }
}

fn checked_count(a: usize, b: usize) -> Result<usize, i32> {
    a.checked_mul(b)
        .filter(|x| *x <= isize::MAX as usize / 8)
        .ok_or(INVALID)
}

/// # Safety
/// Non-null arguments must refer to aligned buffers of the reported lengths.
/// Input lengths are n*k, k*k and (when used) n; output has k*k writable f64s.
/// Output must be disjoint from inputs. Null optional buffers are allowed.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_covariance(
    n: usize,
    k: usize,
    method: u32,
    lag: usize,
    scores: *const f64,
    inverse_bread: *const f64,
    leverage: *const f64,
    labels: *const i64,
    result: *mut f64,
) -> i32 {
    if n == 0 || k == 0 || n <= k || scores.is_null() || inverse_bread.is_null() || result.is_null()
    {
        return INVALID;
    }
    let (Ok(nk), Ok(kk)) = (checked_count(n, k), checked_count(k, k)) else {
        return INVALID;
    };
    let scores = slice::from_raw_parts(scores, nk);
    let bread = slice::from_raw_parts(inverse_bread, kk);
    if !scores.iter().chain(bread).all(|v| v.is_finite()) {
        return INVALID;
    }
    let mut meat = vec![0.; kk];
    match method {
        0..=3 => {
            let hats = if method >= 2 {
                if leverage.is_null() {
                    return LEVERAGE;
                }
                Some(slice::from_raw_parts(leverage, n))
            } else {
                None
            };
            for (i, row) in scores.chunks_exact(k).enumerate() {
                let scale = if let Some(h) = hats {
                    let remaining = 1. - h[i];
                    if !h[i].is_finite() || h[i] < 0. || remaining <= (n as f64) * f64::EPSILON {
                        return LEVERAGE;
                    }
                    if method == 2 {
                        1. / remaining
                    } else {
                        1. / (remaining * remaining)
                    }
                } else {
                    hc_scale(n, k, method)
                };
                outer(&mut meat, row, row, scale);
            }
        }
        4 | 5 => {
            if labels.is_null() {
                return CLUSTERS;
            }
            let groups = slice::from_raw_parts(labels, n);
            let mut totals: BTreeMap<i64, Vec<f64>> = BTreeMap::new();
            for (id, row) in groups.iter().zip(scores.chunks_exact(k)) {
                let sum = totals.entry(*id).or_insert_with(|| vec![0.; k]);
                for (s, x) in sum.iter_mut().zip(row) {
                    *s += x;
                }
            }
            let g = totals.len();
            if g < 2 {
                return CLUSTERS;
            }
            let mut scale = g as f64 / (g - 1) as f64;
            if method == 5 {
                scale *= (n - 1) as f64 / (n - k) as f64;
            }
            for sum in totals.values() {
                outer(&mut meat, sum, sum, scale);
            }
        }
        6 => {
            if labels.is_null() || lag >= n {
                return TIME;
            }
            let time = slice::from_raw_parts(labels, n);
            let step = i128::from(time[1]) - i128::from(time[0]);
            if step <= 0
                || time
                    .windows(2)
                    .any(|w| i128::from(w[1]) - i128::from(w[0]) != step)
            {
                return TIME;
            }
            for (i, row) in scores.chunks_exact(k).enumerate() {
                outer(&mut meat, row, row, 1.);
                for l in 1..=lag.min(i) {
                    let past = &scores[(i - l) * k..(i - l + 1) * k];
                    let weight = 1. - l as f64 / (lag + 1) as f64;
                    outer(&mut meat, row, past, weight);
                    outer(&mut meat, past, row, weight);
                }
            }
        }
        _ => return INVALID,
    }
    contract(k, bread, &mut meat, slice::from_raw_parts_mut(result, kk))
}

/// # Safety
/// Inputs must be aligned, readable buffers: k*n design entries (one contiguous
/// vector per parameter), n residuals, and k*k row-major inverse bread entries.
/// Result must be a disjoint, aligned writable buffer of k*k entries.
/// Method 0 is HC0 and method 1 is HC1; other methods need leverage.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_hc_from_design(
    n: usize,
    k: usize,
    method: u32,
    design: *const f64,
    residuals: *const f64,
    inverse_bread: *const f64,
    result: *mut f64,
) -> i32 {
    if method > 1
        || n <= k
        || k == 0
        || design.is_null()
        || residuals.is_null()
        || inverse_bread.is_null()
        || result.is_null()
    {
        return INVALID;
    }
    let (Ok(nk), Ok(kk)) = (checked_count(n, k), checked_count(k, k)) else {
        return INVALID;
    };
    let x = slice::from_raw_parts(design, nk);
    let residuals = slice::from_raw_parts(residuals, n);
    let bread = slice::from_raw_parts(inverse_bread, kk);
    if !bread.iter().all(|v| v.is_finite()) {
        return INVALID;
    }
    let mut meat = vec![0.; kk];
    let scale = hc_scale(n, k, method);
    let mut score = vec![0.; k];
    for (i, residual) in residuals.iter().enumerate() {
        for (cell, column) in score.iter_mut().zip(x.chunks_exact(n)) {
            *cell = residual * column[i];
            if !cell.is_finite() {
                return INVALID;
            }
        }
        outer(&mut meat, &score, &score, scale);
    }
    contract(k, bread, &mut meat, slice::from_raw_parts_mut(result, kk))
}

/// # Safety
/// Projection holds k*n row-major entries of (X'X)^-1 X' and residuals n entries.
/// Result must be a disjoint, aligned writable buffer of k*k entries.
/// Method 0 is HC0 and method 1 is HC1. Each row's influence on the coefficients is
/// formed before squaring, so nearly collinear designs do not cancel.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_hc_from_projection(
    n: usize,
    k: usize,
    method: u32,
    projection: *const f64,
    residuals: *const f64,
    result: *mut f64,
) -> i32 {
    if method > 1
        || n <= k
        || k == 0
        || projection.is_null()
        || residuals.is_null()
        || result.is_null()
    {
        return INVALID;
    }
    let (Ok(nk), Ok(kk)) = (checked_count(n, k), checked_count(k, k)) else {
        return INVALID;
    };
    let rows = slice::from_raw_parts(projection, nk);
    let mut covariance = vec![0.; kk];
    let mut influence = vec![0.; k];
    for (i, residual) in slice::from_raw_parts(residuals, n).iter().enumerate() {
        for (cell, row) in influence.iter_mut().zip(rows.chunks_exact(n)) {
            *cell = residual * row[i];
            if !cell.is_finite() {
                return INVALID;
            }
        }
        outer(&mut covariance, &influence, &influence, 1.);
    }
    let scale = hc_scale(n, k, method);
    for cell in &mut covariance {
        *cell *= scale;
        if !cell.is_finite() {
            return NONFINITE;
        }
    }
    slice::from_raw_parts_mut(result, kk).copy_from_slice(&covariance);
    0
}

fn contract(k: usize, bread: &[f64], meat: &mut [f64], result: &mut [f64]) -> i32 {
    let mut left = vec![0.; meat.len()];
    for i in 0..k {
        for j in 0..k {
            left[i * k + j] = (0..k).map(|l| bread[i * k + l] * meat[l * k + j]).sum();
        }
    }
    for i in 0..k {
        for j in 0..=i {
            let cell: f64 = (0..k).map(|l| left[i * k + l] * bread[j * k + l]).sum();
            if !cell.is_finite() {
                return NONFINITE;
            }
            meat[i * k + j] = cell;
            meat[j * k + i] = cell;
        }
    }
    result.copy_from_slice(meat);
    0
}

/// # Safety
/// Covariance and output must point to nonoverlapping, aligned buffers of k*k and k f64s.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_standard_errors(
    k: usize,
    covariance: *const f64,
    output: *mut f64,
) -> i32 {
    let Ok(kk) = checked_count(k, k) else {
        return INVALID;
    };
    if k == 0 || covariance.is_null() || output.is_null() {
        return INVALID;
    }
    let matrix = slice::from_raw_parts(covariance, kk);
    if !(0..k).all(|i| matrix[i * k + i].is_finite() && matrix[i * k + i] >= 0.) {
        return NONFINITE;
    }
    for i in 0..k {
        output.add(i).write(matrix[i * k + i].sqrt());
    }
    0
}
