use super::{partials::partials, AMBIGUOUS_ORDER, INVALID, OK};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::slice;

fn sum(values: impl IntoIterator<Item = f64>) -> f64 {
    let mut scratch = [0.0; 64];
    let Some(parts) = partials(values, &mut scratch) else {
        return f64::NAN;
    };
    let mut terms = parts.iter().rev().copied();
    let mut high = terms.next().unwrap_or(0.0);
    while let Some(term) = terms.next() {
        let rounded = high + term;
        let low = term - (rounded - high);
        high = rounded;
        if low != 0.0 {
            if terms
                .next()
                .is_some_and(|tail| tail.is_sign_negative() == low.is_sign_negative())
            {
                let twice = low + low;
                if (high + twice) - high == twice {
                    high += twice;
                }
            }
            break;
        }
    }
    high
}

fn dot(x: &[f64], y: &[f64]) -> f64 {
    sum(x.iter().zip(y).flat_map(|(&a, &b)| {
        let product = a * b;
        [product, a.mul_add(b, -product)]
    }))
}

fn standardize(x: &mut [f64]) -> Result<(), i32> {
    let (mut min, mut max) = (f64::INFINITY, f64::NEG_INFINITY);
    for &v in x.iter() {
        if !v.is_finite() {
            return Err(INVALID);
        }
        min = min.min(v);
        max = max.max(v);
    }
    if min == max {
        return Err(INVALID);
    }
    let exponent = min.abs().max(max.abs()).to_bits() & f64::INFINITY.to_bits();
    let unit = f64::from_bits(exponent).max(f64::MIN_POSITIVE);
    let midpoint = (min / unit + max / unit) * 0.5;
    for v in &mut *x {
        *v = *v / unit - midpoint;
    }
    let mean = sum(x.iter().copied()) / x.len() as f64;
    for v in &mut *x {
        *v -= mean;
    }
    let scale = (dot(x, x) / x.len() as f64).sqrt();
    if !scale.is_finite() || scale == 0.0 {
        return Err(INVALID);
    }
    for v in x {
        *v /= scale;
    }
    Ok(())
}

#[derive(Clone, Copy, Default)]
struct Bounds {
    low: f64,
    high: f64,
}

impl Bounds {
    /// Require separation even when each rounded moment moves to either adjacent float.
    fn squared_deviation(moment: f64, center: f64) -> Self {
        let left = (moment.next_down() - center).next_down();
        let right = (moment.next_up() - center).next_up();
        let nearest = left.max(0.0).max(-right);
        Self {
            low: nearest.powi(2).next_down().max(0.0),
            high: left.abs().max(right.abs()).powi(2).next_up(),
        }
    }

    fn min_contrast(self, other: Self, reverse: Self, forward: Self) -> f64 {
        let own = (self.low - other.high).next_down();
        let residual = (reverse.low - forward.high).next_down();
        (own + residual).next_down()
    }
}

fn negentropy(values: &[f64]) -> Result<Bounds, i32> {
    let n = values.len() as f64;
    let first = sum(values.iter().map(|v| {
        let x = v.abs();
        if x < 1.0 {
            (2.0 * (x * 0.5).sinh().powi(2)).ln_1p()
        } else {
            x + (-2.0 * x).exp().ln_1p() - std::f64::consts::LN_2
        }
    })) / n;
    let second = sum(values.iter().map(|x| x * (-0.5 * x * x).exp())) / n;
    if !first.is_finite() || !second.is_finite() {
        return Err(INVALID);
    }
    let u = Bounds::squared_deviation(first, 0.37457);
    let v = Bounds::squared_deviation(second, 0.0);
    Ok(Bounds {
        low: ((79.047 * u.low).next_down() + (7.4129 * v.low).next_down()).next_down(),
        high: ((79.047 * u.high).next_up() + (7.4129 * v.high).next_up()).next_up(),
    })
}

/// The columns are already centered. Standardize the projection relative to its
/// input so an unchanged column has scale one even if its squared norm rounded.
fn residual(
    y: &[f64],
    x: &[f64],
    slope: f64,
    original_squared_norm: f64,
    work: &mut [f64],
) -> Result<Bounds, i32> {
    for (out, (&v, &u)) in work.iter_mut().zip(y.iter().zip(x)) {
        *out = (-slope).mul_add(u, v);
    }
    let relative_scale = (dot(work, work) / original_squared_norm).sqrt();
    if !relative_scale.is_finite() || relative_scale == 0.0 {
        return Err(INVALID);
    }
    for v in &mut *work {
        *v /= relative_scale;
    }
    negentropy(work)
}

fn exogenous(columns: &mut [(usize, &mut [f64])], work: &mut [f64]) -> Result<usize, i32> {
    let n = columns.len();
    let mut own = [Bounds::default(); 20];
    let mut norm = [0.0; 20];
    let mut losses = [[Bounds::default(); 20]; 20];
    for (i, (_, x)) in columns.iter_mut().enumerate() {
        standardize(x)?;
        norm[i] = dot(x, x);
        own[i] = negentropy(x)?;
    }
    for (i, (_, x)) in columns.iter().enumerate() {
        for (j, (_, y)) in columns[..i].iter().enumerate() {
            let cross = dot(x, y);
            let rho = cross / (norm[i] * norm[j]).sqrt();
            if !rho.is_finite() || 1.0 - rho.abs() < 1e-12 {
                return Err(INVALID);
            }
            let xy = residual(x, y, cross / norm[j], norm[i], work)?;
            let yx = residual(y, x, cross / norm[i], norm[j], work)?;
            let low = own[i].min_contrast(own[j], yx, xy);
            let high = -own[j].min_contrast(own[i], xy, yx);
            let penalty = |a: f64, b: f64| Bounds {
                low: a.min(0.0).powi(2).next_down().max(0.0),
                high: b.min(0.0).powi(2).next_up(),
            };
            losses[i][j] = penalty(high, low);
            losses[j][i] = penalty(-low, -high);
        }
    }
    let mut scores = [Bounds::default(); 20];
    for (score, row) in scores.iter_mut().zip(&losses).take(n) {
        score.low = sum(row[..n].iter().map(|x| x.low)).next_down();
        score.high = sum(row[..n].iter().map(|x| x.high)).next_up();
    }
    (0..n)
        .find(|&i| (0..n).all(|j| i == j || scores[i].high < scores[j].low))
        .ok_or(AMBIGUOUS_ORDER)
}

/// Column-major projections for v1. Preserve its separate multiply, subtract and divide
/// operations and leave the order of the entropy reduction to the legacy implementation.
///
/// # Safety
/// Inputs contain rows * width aligned doubles and the width correlations for target.
/// Output exclusively owns rows * (width - 1) disjoint, writable doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_standardized_residuals_v1(
    data: *const f64,
    rows: usize,
    width: usize,
    target: usize,
    correlations: *const f64,
    output: *mut f64,
) -> i32 {
    if data.is_null()
        || output.is_null()
        || correlations.is_null()
        || !(2..=20).contains(&width)
        || target >= width
        || rows == 0
        || rows > isize::MAX as usize / 8 / width
    {
        return INVALID;
    }
    let columns = slice::from_raw_parts(data, rows * width);
    let rho = slice::from_raw_parts(correlations, width);
    let y = &columns[target * rows..(target + 1) * rows];
    let work = slice::from_raw_parts_mut(
        output.cast::<std::mem::MaybeUninit<f64>>(),
        rows * (width - 1),
    );
    let predictors = columns
        .chunks_exact(rows)
        .zip(rho)
        .enumerate()
        .filter(|(j, _)| *j != target);
    for (out, (_, (x, &slope))) in work.chunks_exact_mut(rows).zip(predictors) {
        let scale = (1.0 - slope * slope).sqrt();
        for (v, (&response, &predictor)) in out.iter_mut().zip(y.iter().zip(x)) {
            v.write((response - slope * predictor) / scale);
        }
    }
    OK
}

/// Order the columns of one sample, overwriting it with projections.
fn order_columns(data: &mut [f64], rows: usize, order: &mut [usize]) -> Result<(), i32> {
    let mut columns: Vec<_> = data.chunks_exact_mut(rows).enumerate().collect();
    let mut work = vec![0.0; rows];
    let (last, leading) = order.split_last_mut().ok_or(INVALID)?;
    for slot in leading {
        let index = exogenous(&mut columns, &mut work)?;
        let (chosen, source) = columns.remove(index);
        *slot = chosen;
        let norm = dot(source, source);
        for (_, y) in &mut columns {
            let slope = dot(source, y) / norm;
            for (v, x) in y.iter_mut().zip(source.iter()) {
                *v = (-slope).mul_add(*x, *v);
            }
        }
    }
    *last = columns[0].0;
    Ok(())
}

fn valid_shape(rows: usize, width: usize) -> bool {
    (2..=20).contains(&width) && rows >= 30 && rows <= isize::MAX as usize / 8 / width
}

/// DirectLiNGAM pairwise likelihood ordering, without changing the legacy estimator.
///
/// # Safety
/// The caller supplies disjoint, aligned, exclusively owned buffers for rows * width
/// column-major doubles and width output indices.
#[no_mangle]
pub unsafe extern "C" fn arboris_direct_lingam_order(
    data: *mut f64,
    rows: usize,
    width: usize,
    order: *mut usize,
) -> i32 {
    if data.is_null() || order.is_null() || !valid_shape(rows, width) {
        return INVALID;
    }
    let mut result = [0; 20];
    let data = slice::from_raw_parts_mut(data, rows * width);
    if let Err(status) = order_columns(data, rows, &mut result[..width]) {
        return status;
    }
    std::ptr::copy_nonoverlapping(result.as_ptr(), order, width);
    OK
}

/// One order per resample: draw r takes row indices[r * size + i] of the column-major data
/// as its row i. Draws run on up to `threads` threads; each depends only on its own
/// indices, so the thread count never changes a result.
///
/// Every draw gets its own status: 0 for a determined order, 4 when no order is separated at
/// floating-point resolution, and 1 when a column is constant or collinear in the draw.
/// The orders of draws without status 0 are zero.
///
/// # Safety
/// Data holds rows * width doubles, indices draws * size row numbers, orders draws * width
/// writable entries and statuses draws writable entries. Buffers are aligned and disjoint.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn arboris_direct_lingam_order_resamples(
    data: *const f64,
    rows: usize,
    width: usize,
    indices: *const u32,
    draws: usize,
    size: usize,
    threads: usize,
    orders: *mut usize,
    statuses: *mut i32,
) -> i32 {
    if data.is_null()
        || indices.is_null()
        || orders.is_null()
        || statuses.is_null()
        || !valid_shape(rows, width)
        || !valid_shape(size, width)
        || draws == 0
        || draws > isize::MAX as usize / 8 / size.max(width)
        || threads == 0
    {
        return INVALID;
    }
    let columns = slice::from_raw_parts(data, rows * width);
    let indices = slice::from_raw_parts(indices, draws * size);
    if indices.iter().any(|&row| row as usize >= rows) {
        return INVALID;
    }
    let orders = slice::from_raw_parts_mut(orders, draws * width);
    let statuses = slice::from_raw_parts_mut(statuses, draws);
    let chunk = draws.div_ceil(threads.min(draws));
    let finished = catch_unwind(AssertUnwindSafe(|| {
        std::thread::scope(|scope| {
            for ((picks, orders), statuses) in indices
                .chunks(chunk * size)
                .zip(orders.chunks_mut(chunk * width))
                .zip(statuses.chunks_mut(chunk))
            {
                scope.spawn(move || {
                    let mut sample = vec![0.0; size * width];
                    for ((picked, order), status) in picks
                        .chunks_exact(size)
                        .zip(orders.chunks_exact_mut(width))
                        .zip(statuses)
                    {
                        for (target, source) in sample
                            .chunks_exact_mut(size)
                            .zip(columns.chunks_exact(rows))
                        {
                            for (value, &row) in target.iter_mut().zip(picked) {
                                *value = source[row as usize];
                            }
                        }
                        *status = match order_columns(&mut sample, size, order) {
                            Ok(()) => OK,
                            Err(code) => {
                                order.fill(0);
                                code
                            }
                        };
                    }
                });
            }
        })
    }));
    if finished.is_ok() {
        OK
    } else {
        INVALID
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_once_after_cancellation_and_subnormal_tail() {
        let half = f64::EPSILON / 2.0;
        let tail = f64::from_bits(1);
        assert_eq!(sum([1.0, half]), 1.0);
        assert_eq!(sum([1.0, half, tail]), 1.0_f64.next_up());
        assert_eq!(sum([-tail, -half, -1.0]), (-1.0_f64).next_down());
        assert_eq!(sum([1.0, tail, -1.0]), tail);
        assert!(partials([1.0, tail], &mut [0.0]).is_none());
    }
}
