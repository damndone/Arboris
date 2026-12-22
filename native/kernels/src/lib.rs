//! Math kernels for workbench.native_kernels. Each one repeats the reference's arithmetic in
//! the reference's order, so results are bit-identical; threads only split independent work.
//! Callers validate arguments; a panic becomes a nonzero status, never an unwind into C.
mod group_rows;
mod numpy_rng;
mod numpy_sum;
mod python_sum;

use numpy_rng::Rng;
use std::panic::catch_unwind;
use std::slice;
use std::thread;

pub const ABI_VERSION: i32 = 2;
const MAX_THREADS: usize = 8;

#[no_mangle]
pub extern "C" fn arboris_kernels_abi() -> i32 {
    ABI_VERSION
}

fn threads_for(work: usize) -> usize {
    if work < 2_000_000 {
        return 1;
    }
    thread::available_parallelism().map_or(1, |n| n.get()).min(MAX_THREADS)
}

fn guarded(body: impl FnOnce() + std::panic::UnwindSafe) -> i32 {
    if catch_unwind(body).is_ok() { 0 } else { 1 }
}

/// Fills `out[i]` from `seeds[i]`; `one` gets the replicate's generator and a private buffer.
fn over_seeds(seeds: &[u64], out: &mut [f64], size: usize, work: usize,
              one: &(impl Fn(&mut Rng, &mut [f64]) -> f64 + Sync)) {
    let threads = threads_for(work);
    let chunk = seeds.len().div_ceil(threads).max(1);
    thread::scope(|scope| {
        for (seed_part, out_part) in seeds.chunks(chunk).zip(out.chunks_mut(chunk)) {
            scope.spawn(move || {
                let mut buffer = vec![0.0; size];
                for (seed, slot) in seed_part.iter().zip(out_part) {
                    *slot = one(&mut Rng::new(*seed), &mut buffer);
                }
            });
        }
    });
}

fn statistic(id: i32, values: &mut [f64]) -> f64 {
    if id == 0 { numpy_sum::mean(values) } else { numpy_sum::median(values) }
}

/// One bootstrap statistic per seed: `values[rng.integers(0, n, n)]`, then mean (0) or median (1).
///
/// # Safety
/// `values` holds `n` doubles; `seeds` and `out` hold `count` items each.
#[no_mangle]
pub unsafe extern "C" fn arboris_bootstrap(values: *const f64, n: usize, seeds: *const u64,
                                           count: usize, statistic_id: i32, out: *mut f64) -> i32 {
    let values = slice::from_raw_parts(values, n);
    let seeds = slice::from_raw_parts(seeds, count);
    let out = slice::from_raw_parts_mut(out, count);
    let max = (n - 1) as u32;
    guarded(std::panic::AssertUnwindSafe(|| {
        over_seeds(seeds, out, n, n * count, &|rng: &mut Rng, buffer: &mut [f64]| {
            for slot in buffer.iter_mut() {
                *slot = values[rng.bounded(max) as usize];
            }
            statistic(statistic_id, buffer)
        });
    }))
}

/// One mean or median per omitted position in input order.
///
/// # Safety
/// Values and out are disjoint arrays of n doubles. The input is finite and
/// the median path excludes negative zero.
#[no_mangle]
pub unsafe extern "C" fn arboris_jackknife(values: *const f64, n: usize, statistic_id: i32, out: *mut f64) -> i32 {
    if n < 3 || !matches!(statistic_id, 0 | 1) { return 1; }
    let values = slice::from_raw_parts(values, n);
    let out = slice::from_raw_parts_mut(out, n);
    guarded(std::panic::AssertUnwindSafe(|| {
        if statistic_id == 0 {
            numpy_sum::jackknife_means(values, out);
        } else {
            numpy_sum::jackknife_medians(values, out);
        }
    }))
}

fn difference(id: i32, sample: &mut [f64], left: usize) -> f64 {
    let (first, second) = sample.split_at_mut(left);
    statistic(id, first) - statistic(id, second)
}

/// Lexicographic combinations, with both samples gathered in source order.
///
/// # Safety
/// Pooled holds n finite doubles, out holds count doubles disjoint from pooled.
/// The median path excludes negative zero.
#[no_mangle]
pub unsafe extern "C" fn arboris_exact_permutation(pooled: *const f64, n: usize, left: usize,
                                                   count: usize, statistic_id: i32, out: *mut f64) -> i32 {
    if left == 0 || left >= n || count == 0 || !matches!(statistic_id, 0 | 1) { return 1; }
    let pooled = slice::from_raw_parts(pooled, n);
    let out = slice::from_raw_parts_mut(out, count);
    let mut complete = false;
    let status = guarded(std::panic::AssertUnwindSafe(|| {
        let mut chosen: Vec<_> = (0..left).collect();
        let mut sample = vec![0.0; n];
        for (state, slot) in out.iter_mut().enumerate() {
            let mut next = 0;
            for (i, &value) in pooled.iter().enumerate() {
                if next < left && chosen[next] == i {
                    sample[next] = value;
                    next += 1;
                } else {
                    sample[left + i - next] = value;
                }
            }
            *slot = difference(statistic_id, &mut sample, left);
            let Some(pivot) = (0..left).rfind(|&i| chosen[i] < n - left + i) else {
                complete = state + 1 == count;
                break;
            };
            chosen[pivot] += 1;
            for i in pivot + 1..left {
                chosen[i] = chosen[i - 1] + 1;
            }
        }
    }));
    if complete { status } else { 1 }
}

/// One two-sample statistic per seed: `rng.permutation(pooled)`, then the difference of the
/// means (0) or medians (1) of the first `left` values and the rest.
///
/// # Safety
/// `pooled` holds `n` doubles; `seeds` and `out` hold `count` items each.
#[no_mangle]
pub unsafe extern "C" fn arboris_permutation(pooled: *const f64, n: usize, left: usize,
                                             seeds: *const u64, count: usize, statistic_id: i32,
                                             out: *mut f64) -> i32 {
    let pooled = slice::from_raw_parts(pooled, n);
    let seeds = slice::from_raw_parts(seeds, count);
    let out = slice::from_raw_parts_mut(out, count);
    guarded(std::panic::AssertUnwindSafe(|| {
        over_seeds(seeds, out, n, n * count, &|rng: &mut Rng, buffer: &mut [f64]| {
            buffer.copy_from_slice(pooled);
            for i in (1..n).rev() {
                buffer.swap(i, rng.interval(i as u32) as usize);
            }
            difference(statistic_id, buffer, left)
        });
    }))
}

/// Sample variances of row totals after omitting each column. A column-major
/// matrix reduces across its rows by sequential additions in column order.
///
/// # Safety
/// Values holds rows * columns doubles in Fortran order. Out holds columns
/// writable doubles disjoint from values.
#[no_mangle]
pub unsafe extern "C" fn arboris_omission_variances(values: *const f64, rows: usize, columns: usize,
                                                    out: *mut f64) -> i32 {
    if rows < 2 || columns < 3 { return 1; }
    let values = slice::from_raw_parts(values, rows * columns);
    let out = slice::from_raw_parts_mut(out, columns);
    guarded(std::panic::AssertUnwindSafe(|| {
        let mut prefix = vec![0.0; rows];
        let mut totals = vec![0.0; rows];
        for (i, omitted) in values.chunks_exact(rows).enumerate() {
            totals.copy_from_slice(&prefix);
            for column in values[(i + 1) * rows..].chunks_exact(rows) {
                for (sum, value) in totals.iter_mut().zip(column) {
                    *sum += value;
                }
            }
            let mean = numpy_sum::mean(&totals);
            for sum in &mut totals {
                *sum -= mean;
                *sum *= *sum;
            }
            out[i] = numpy_sum::reduce(&totals) / (rows - 1) as f64;
            for (sum, value) in prefix.iter_mut().zip(omitted) {
                *sum += value;
            }
        }
    }))
}

/// Sum weighted products or squared differences of ordered observation pairs.
///
/// # Safety
/// Values holds n doubles, weights holds n * n row-major doubles, and out
/// addresses one writable double disjoint from both inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_weighted_pairs(values: *const f64, weights: *const f64, n: usize,
                                                squared: u8, out: *mut f64) -> i32 {
    if n == 0 || squared > 1 || n > isize::MAX as usize / 8 / n { return 1; }
    let values = slice::from_raw_parts(values, n);
    let weights = slice::from_raw_parts(weights, n * n);
    guarded(|| {
        *out = 0.0 + if squared == 1 {
            numpy_sum::weighted_pairs::<true>(values, weights, 0)
        } else {
            numpy_sum::weighted_pairs::<false>(values, weights, 0)
        };
    })
}

/// Silhouette scores over a stable partition. Status 2 requests NumPy handling
/// for nonfinite group means, including distances to zero-norm observations.
///
/// # Safety
/// Distances holds n*n doubles, positions a permutation of n indices, offsets
/// groups+1 boundaries, and out n writable doubles disjoint from all inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_silhouette(distances: *const f64, n: usize, positions: *const u64,
                                            offsets: *const u64, groups: usize, out: *mut f64) -> i32 {
    let distances = slice::from_raw_parts(distances, n * n);
    let positions = slice::from_raw_parts(positions, n);
    let offsets = slice::from_raw_parts(offsets, groups + 1);
    let out = slice::from_raw_parts_mut(out, n);
    let mut supported = true;
    let status = guarded(std::panic::AssertUnwindSafe(|| {
        let mut sample = Vec::with_capacity(n);
        for (i, row) in distances.chunks_exact(n).enumerate() {
            let mut own = 0.0;
            let mut nearest = f64::INFINITY;
            for pair in offsets.windows(2) {
                let members = &positions[pair[0] as usize..pair[1] as usize];
                sample.clear();
                for &position in members {
                    if position as usize != i {
                        sample.push(row[position as usize]);
                    }
                }
                let mean = if sample.is_empty() { 0.0 } else { numpy_sum::mean(&sample) };
                if !mean.is_finite() {
                    supported = false;
                    return;
                }
                if sample.len() < members.len() {
                    own = mean;
                } else {
                    nearest = nearest.min(mean);
                }
            }
            let scale = own.max(nearest);
            out[i] = if scale > 0.0 { (nearest - own) / scale } else { 0.0 };
        }
    }));
    if status == 0 && !supported { 2 } else { status }
}

/// Every squared term is at most the dot product of a vector with itself:
/// all partial sums are nonnegative. Ignore subnormal terms and defer any
/// case where a sum could overflow to the original norm implementation.
///
/// # Safety
/// Matrix holds rows * width doubles in the specified layout. Scales holds
/// width doubles. Positions and out hold count items, disjoint from inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_norm_bounds(matrix: *const f64, rows: usize, width: usize, fortran: u8,
                                             scales: *const f64, anchor: usize, positions: *const i64,
                                             count: usize, out: *mut f64) -> i32 {
    if width == 0 || anchor >= rows || rows > isize::MAX as usize / 8 / width { return 1; }
    let matrix = slice::from_raw_parts(matrix, rows * width);
    let scales = slice::from_raw_parts(scales, width);
    let positions = slice::from_raw_parts(positions, count);
    let out = slice::from_raw_parts_mut(out, count);
    if scales.iter().any(|&s| s <= 0.0 || !s.is_finite()) { return 2; }
    let (stride, step) = if fortran == 0 { (width, 1) } else { (1, rows) };
    let safe_square = f64::MAX / (2.0 * width as f64);
    for (&other, bound) in positions.iter().zip(out) {
        let other = other as usize;
        if other >= rows { return 1; }
        let mut largest = 0.0_f64;
        for (j, scale) in scales.iter().enumerate() {
            let delta = matrix[anchor * stride + j * step] - matrix[other * stride + j * step];
            let z = delta / scale;
            let square = z * z;
            if !square.is_finite() || square >= safe_square { return 2; }
            largest = largest.max(square);
        }
        *bound = if largest.is_normal() { largest.sqrt() } else { 0.0 };
    }
    0
}

/// For each row: the squared distance to its nearest center and that center's first index.
fn nearest(row: &[f64], centers: &[f64], d: usize, squares: &mut [f64]) -> (f64, usize) {
    let mut best = (f64::INFINITY, 0);
    let mut first = true;
    for (index, center) in centers.chunks_exact(d).enumerate() {
        for ((slot, value), mean) in squares.iter_mut().zip(row).zip(center) {
            let difference = value - mean;
            *slot = difference * difference;
        }
        let distance = numpy_sum::reduce(squares);
        if first || distance < best.0 {
            best = (distance, index);
            first = false;
        }
    }
    best
}

/// `np.min(np.square(values[:, None, :] - centers[None, :, :]).sum(axis=2), axis=1)`.
///
/// # Safety
/// `values` holds `n * d` doubles, `centers` `k * d`, `out` `n`.
#[no_mangle]
pub unsafe extern "C" fn arboris_min_distances(values: *const f64, n: usize, d: usize,
                                               centers: *const f64, k: usize, out: *mut f64) -> i32 {
    let values = slice::from_raw_parts(values, n * d);
    let centers = slice::from_raw_parts(centers, k * d);
    let out = slice::from_raw_parts_mut(out, n);
    guarded(std::panic::AssertUnwindSafe(|| {
        let chunk = n.div_ceil(threads_for(n * k * d)).max(1);
        thread::scope(|scope| {
            for (rows, slots) in values.chunks(chunk * d).zip(out.chunks_mut(chunk)) {
                scope.spawn(move || {
                    let mut squares = vec![0.0; d];
                    for (row, slot) in rows.chunks_exact(d).zip(slots) {
                        *slot = nearest(row, centers, d, &mut squares).0;
                    }
                });
            }
        });
    }))
}

/// One Lloyd iteration: `labels` from argmin of the distances, `new_centers` the mean of each
/// cluster's rows, or for an empty cluster the row farthest from its nearest center.
///
/// # Safety
/// `values` holds `n * d` doubles, `centers` and `new_centers` `k * d`, `labels` `n`.
#[no_mangle]
pub unsafe extern "C" fn arboris_lloyd_step(values: *const f64, n: usize, d: usize,
                                            centers: *const f64, k: usize, labels: *mut i64,
                                            new_centers: *mut f64) -> i32 {
    let values = slice::from_raw_parts(values, n * d);
    let centers = slice::from_raw_parts(centers, k * d);
    let labels = slice::from_raw_parts_mut(labels, n);
    let new_centers = slice::from_raw_parts_mut(new_centers, k * d);
    guarded(std::panic::AssertUnwindSafe(|| {
        let chunk = n.div_ceil(threads_for(n * k * d)).max(1);
        let farthest = thread::scope(|scope| {
            let workers: Vec<_> = values.chunks(chunk * d).zip(labels.chunks_mut(chunk))
                .enumerate().map(|(part, (rows, slots))| {
                scope.spawn(move || {
                    let mut squares = vec![0.0; d];
                    let mut far = (f64::NEG_INFINITY, 0);
                    for (i, (row, slot)) in rows.chunks_exact(d).zip(slots).enumerate() {
                        let (distance, label) = nearest(row, centers, d, &mut squares);
                        *slot = label as i64;
                        if distance > far.0 {
                            far = (distance, part * chunk + i);
                        }
                    }
                    far
                })
            }).collect();
            let mut far = (f64::NEG_INFINITY, 0);
            for worker in workers {
                let part = worker.join().unwrap();
                if part.0 > far.0 {
                    far = part;
                }
            }
            far.1
        });
        let mut counts = vec![0u64; k];
        if d == 1 {
            // A single column makes `members.mean(axis=0)` one reduction along the rows.
            let mut members = vec![Vec::new(); k];
            for (value, label) in values.iter().zip(labels.iter()) {
                members[*label as usize].push(*value);
            }
            for (cluster, group) in members.iter().enumerate() {
                counts[cluster] = group.len() as u64;
                new_centers[cluster] = numpy_sum::reduce(group);
            }
        } else {
            // Otherwise each cluster's sum folds its rows in row order, from the identity.
            new_centers.fill(0.0);
            for (row, label) in values.chunks_exact(d).zip(labels.iter()) {
                let label = *label as usize;
                for (slot, value) in new_centers[label * d..(label + 1) * d].iter_mut().zip(row) {
                    *slot += value;
                }
                counts[label] += 1;
            }
        }
        for (target, count) in new_centers.chunks_exact_mut(d).zip(&counts) {
            if *count == 0 {
                target.copy_from_slice(&values[farthest * d..(farthest + 1) * d]);
            } else {
                for slot in target.iter_mut() {
                    *slot /= *count as f64;
                }
            }
        }
    }))
}

/// The Cox time-interaction score sweep when every failure time is distinct, in the order of
/// ph_score_test's loop. `rows` lists row indices by descending time, `g` the centered log
/// time of each row, `score` holds `p` values and `information` `2p * 2p` in row order.
///
/// # Safety
/// `x` holds `n * p` doubles, `weights` and `g` `n`, `rows` `n`, `event` `n`, as above for the rest.
#[no_mangle]
pub unsafe extern "C" fn arboris_ph_sweep(x: *const f64, n: usize, p: usize, weights: *const f64,
                                          g: *const f64, rows: *const i64, event: *const u8,
                                          score: *mut f64, information: *mut f64) -> i32 {
    let x = slice::from_raw_parts(x, n * p);
    let weights = slice::from_raw_parts(weights, n);
    let g = slice::from_raw_parts(g, n);
    let rows = slice::from_raw_parts(rows, n);
    let event = slice::from_raw_parts(event, n);
    let score = slice::from_raw_parts_mut(score, p);
    let information = slice::from_raw_parts_mut(information, 4 * p * p);
    guarded(std::panic::AssertUnwindSafe(|| {
        let mut s0 = 0.0;
        let mut s1 = vec![0.0; p];
        let mut s2 = vec![0.0; p * p];
        let mut mean = vec![0.0; p];
        let wide = 2 * p;
        for &row in rows {
            let row = row as usize;
            let (values, weight) = (&x[row * p..(row + 1) * p], weights[row]);
            s0 += weight;
            for i in 0..p {
                s1[i] += values[i] * weight;
                for j in 0..p {
                    s2[i * p + j] += values[i] * (values[j] * weight);
                }
            }
            if event[row] == 0 {
                continue;
            }
            let time = g[row];
            for i in 0..p {
                score[i] += time * (0.0 + values[i]);
                mean[i] = s1[i] / s0;
                score[i] -= time * mean[i];
            }
            for i in 0..p {
                for j in 0..p {
                    let variance = s2[i * p + j] / s0 - mean[i] * mean[j];
                    let scaled = time * variance;
                    information[i * wide + j] += variance;
                    information[i * wide + p + j] += scaled;
                    information[(i + p) * wide + j] += scaled;
                    information[(i + p) * wide + p + j] += time * time * variance;
                }
            }
        }
    }))
}

/// `sum(map(float, values))` as CPython computes it, into `out`.
///
/// # Safety
/// `values` holds `n` doubles and `out` one; `n` is at least 1.
#[no_mangle]
pub unsafe extern "C" fn arboris_python_sum(values: *const f64, n: usize, out: *mut f64) -> i32 {
    let values = slice::from_raw_parts(values, n);
    guarded(std::panic::AssertUnwindSafe(|| {
        *out = python_sum::sum(values);
    }))
}
