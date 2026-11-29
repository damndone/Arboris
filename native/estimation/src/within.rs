//! In-place alternating projections in stable observation and group order.
use super::{INVALID, NUMERICAL_ERROR};
use std::slice;

const NOT_CONVERGED: i32 = 4;
const RELATIVE_TOLERANCE: f64 = 16.0 * f64::EPSILON;

fn counts(codes: &[usize], levels: usize) -> Result<Vec<usize>, i32> {
    let mut count = vec![0; levels];
    for &id in codes {
        *count.get_mut(id).ok_or(INVALID)? += 1;
    }
    if count.contains(&0) {
        return Err(INVALID);
    }
    Ok(count)
}

fn sweep(
    values: &mut [f64],
    codes: &[usize],
    count: &[usize],
    sums: &mut [f64],
) -> Result<f64, i32> {
    let means = &mut sums[..count.len()];
    means.fill(0.0);
    for (&value, &id) in values.iter().zip(codes) {
        means[id] += value;
    }
    let mut largest = 0.0_f64;
    for (mean, &n) in means.iter_mut().zip(count) {
        *mean /= n as f64;
        if !mean.is_finite() {
            return Err(NUMERICAL_ERROR);
        }
        largest = largest.max(mean.abs());
    }
    for (value, &id) in values.iter_mut().zip(codes) {
        *value -= means[id];
        if !value.is_finite() {
            return Err(NUMERICAL_ERROR);
        }
    }
    Ok(largest)
}

/// # Safety
/// values owns n*k writable column-major doubles. Each dense group-code buffer
/// holds n usize entries. iterations owns k writable entries. Buffers are disjoint.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_two_way_within(
    n: usize,
    k: usize,
    entities: usize,
    periods: usize,
    limit: usize,
    entity: *const usize,
    time: *const usize,
    values: *mut f64,
    iterations: *mut usize,
) -> i32 {
    let Some(len) = n.checked_mul(k) else {
        return INVALID;
    };
    if len == 0
        || len > isize::MAX as usize / 8
        || limit == 0
        || entities == 0
        || periods == 0
        || entities > n
        || periods > n
        || entity.is_null()
        || time.is_null()
        || values.is_null()
        || iterations.is_null()
    {
        return INVALID;
    }
    let result = (|| {
        let entity = slice::from_raw_parts(entity, n);
        let time = slice::from_raw_parts(time, n);
        let entity_counts = counts(entity, entities)?;
        let time_counts = counts(time, periods)?;
        let matrix = slice::from_raw_parts_mut(values, len);
        let steps = slice::from_raw_parts_mut(iterations, k);
        let mut sums = vec![0.; entities.max(periods)];
        for (column, used) in matrix.chunks_exact_mut(n).zip(steps) {
            if !column.iter().all(|x| x.is_finite()) {
                return Err(INVALID);
            }
            // A group-specific translation lies in the absorbed space. Removing
            // it first preserves precision for large levels with small within variation.
            sums[..entities].fill(f64::NAN);
            for (value, &id) in column.iter_mut().zip(entity) {
                if sums[id].is_nan() {
                    sums[id] = *value;
                }
                *value -= sums[id];
            }
            *used = 0;
            for pass in 1..=limit {
                let a = sweep(column, entity, &entity_counts, &mut sums)?;
                let b = sweep(column, time, &time_counts, &mut sums)?;
                let scale = column.iter().map(|v| v.abs()).fold(0., f64::max);
                if a.max(b) <= RELATIVE_TOLERANCE * scale {
                    *used = pass;
                    break;
                }
            }
            if *used == 0 {
                return Err(NOT_CONVERGED);
            }
        }
        Ok(())
    })();
    result.err().unwrap_or(0)
}
