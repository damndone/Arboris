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
/// holds n usize entries. iterations and rank flags own k writable entries each.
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
    rank_flags: *mut u8,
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
        || rank_flags.is_null()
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
        let flags = slice::from_raw_parts_mut(rank_flags, k);
        let mut sums = vec![0.; entities.max(periods)];
        for ((column, used), flag) in matrix.chunks_exact_mut(n).zip(steps).zip(flags) {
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
            let before = column.iter().map(|v| v.abs()).fold(0., f64::max);
            if before == 0. {
                *flag = 2; // Exactly constant within every entity.
                *used = 0;
                continue;
            }
            *used = 0;
            for pass in 1..=limit {
                let a = sweep(column, entity, &entity_counts, &mut sums)?;
                let b = sweep(column, time, &time_counts, &mut sums)?;
                let scale = column.iter().map(|v| v.abs()).fold(0., f64::max);
                if a.max(b) <= RELATIVE_TOLERANCE * scale {
                    // A relative threshold selects columns for an exact cycle
                    // check. Only that check decides whether a column is aliased.
                    *flag = u8::from(scale / before <= f64::EPSILON * n as f64);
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

// Knuth TwoSum. A zero error certifies the sum of the actual binary64 inputs.
fn exact_add(a: f64, b: f64) -> Result<f64, i32> {
    let sum = a + b;
    let part_b = sum - a;
    let error = (a - (sum - part_b)) + (b - part_b);
    if sum.is_finite() && error == 0. {
        Ok(sum)
    } else {
        Err(6)
    }
}

// Join two distinct roots by height. Return the root that became a child.
fn join(a: usize, b: usize, parent: &mut [usize], height: &mut [u8]) -> usize {
    if height[a] < height[b] {
        parent[a] = b;
        a
    } else {
        parent[b] = a;
        if height[a] == height[b] {
            height[a] += 1;
        }
        b
    }
}

fn component_root(mut v: usize, parent: &mut [usize]) -> usize {
    if parent[v] == usize::MAX {
        parent[v] = v;
    }
    while parent[v] != v {
        parent[v] = parent[parent[v]];
        v = parent[v];
    }
    v
}

/// Count components of the observed bipartite incidence graph without storing edges.
/// # Safety
/// Each dense code buffer holds n readable entries. components owns one writable usize.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_two_way_components(
    n: usize,
    entities: usize,
    periods: usize,
    entity: *const usize,
    time: *const usize,
    components: *mut usize,
) -> i32 {
    let Some(vertices) = entities.checked_add(periods) else {
        return INVALID;
    };
    if entities == 0
        || periods == 0
        || entities > n
        || periods > n
        || n > isize::MAX as usize / size_of::<usize>()
        || vertices > isize::MAX as usize / size_of::<usize>()
        || entity.is_null()
        || time.is_null()
        || components.is_null()
    {
        return INVALID;
    }
    let mut parent = vec![usize::MAX; vertices];
    let mut height = vec![0; vertices];
    let mut count = vertices;
    for (&u, &t) in slice::from_raw_parts(entity, n)
        .iter()
        .zip(slice::from_raw_parts(time, n))
    {
        if u >= entities || t >= periods {
            return INVALID;
        }
        let a = component_root(u, &mut parent);
        let b = component_root(entities + t, &mut parent);
        if a != b {
            join(a, b, &mut parent, &mut height);
            count -= 1;
        }
    }
    if parent.contains(&usize::MAX) {
        return INVALID;
    }
    *components = count;
    0
}

// offset[v] is the potential of v minus its parent's potential.
fn locate(mut v: usize, parent: &[usize], offset: &[f64]) -> Result<(usize, f64), i32> {
    let mut delta = 0.;
    while parent[v] != v {
        delta = exact_add(delta, offset[v])?;
        v = parent[v];
    }
    Ok((v, delta))
}

/// Replace one suspect source column by its exact contrasts on graph cycles.
/// This removes an additive unit/time surface, preserving the within projection.
/// Return 0 for an exact alias, 5 for nonzero contrasts and 6 for uncertain rank.
/// # Safety
/// Both code arrays have n entries. values owns n disjoint writable doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_within_cycles(
    n: usize,
    entities: usize,
    periods: usize,
    entity: *const usize,
    time: *const usize,
    values: *mut f64,
) -> i32 {
    let Some(vertices) = entities.checked_add(periods) else {
        return INVALID;
    };
    if entities == 0
        || periods == 0
        || entities > n
        || periods > n
        || n > isize::MAX as usize / 8
        || vertices > isize::MAX as usize / 8
        || entity.is_null()
        || time.is_null()
        || values.is_null()
    {
        return INVALID;
    }
    let result = (|| {
        let entity = slice::from_raw_parts(entity, n);
        let time = slice::from_raw_parts(time, n);
        let column = slice::from_raw_parts_mut(values, n);
        let mut parent: Vec<_> = (0..vertices).collect();
        let mut height = vec![0_u8; vertices];
        let mut offset = vec![0.; vertices];
        let mut nonzero = false;
        for ((&u, &t), value) in entity.iter().zip(time).zip(column) {
            if u >= entities || t >= periods || !value.is_finite() {
                return Err(INVALID);
            }
            let (a, da) = locate(u, &parent, &offset)?;
            let (b, db) = locate(entities + t, &parent, &offset)?;
            // In an additive column value = potential(unit) - potential(time).
            let diff = exact_add(*value, -exact_add(da, -db)?)?;
            if a == b {
                *value = diff;
                nonzero |= diff != 0.;
            } else {
                let child = join(a, b, &mut parent, &mut height);
                offset[child] = if child == a { diff } else { -diff };
                *value = 0.;
            }
        }
        Ok(if nonzero { 5 } else { 0 })
    })();
    result.unwrap_or_else(|code| code)
}
