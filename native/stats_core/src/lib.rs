//! Finite f64 samples, non-overlapping caller-owned buffers, deterministic serial reductions.
mod contingency;
mod correlation;
mod moments;
use std::slice;

#[no_mangle]
pub extern "C" fn arboris_stats_core_abi() -> i32 {
    1
}

/// Holm, empirical-CDF BH or both group adjustments in one ordering.
///
/// # Safety
/// Input has n doubles. Output is disjoint and has n doubles, or 2*n for grouped tests.
#[no_mangle]
pub unsafe extern "C" fn arboris_adjust_probabilities(
    data: *const f64,
    n: usize,
    method: u8,
    out: *mut f64,
) -> i32 {
    const HOLM: u8 = 0;
    const FDR_BH: u8 = 1;
    const GROUPED: u8 = 2;
    if data.is_null() || out.is_null() || method > GROUPED || n > isize::MAX as usize / 16 {
        return 1;
    }
    let p = slice::from_raw_parts(data, n);
    if !p.iter().all(|x| (0.0..=1.0).contains(x)) {
        return 1;
    }
    let mut order: Vec<_> = (0..n).collect();
    order.sort_unstable_by(|&a, &b| {
        if p[a] == p[b] {
            a.cmp(&b)
        } else {
            p[a].total_cmp(&p[b])
        }
    });
    let result = slice::from_raw_parts_mut(out, if method == GROUPED { 2 * n } else { n });
    if method != FDR_BH {
        let mut previous = 0.0_f64;
        for (rank, &i) in order.iter().enumerate() {
            previous = previous.max((n - rank) as f64 * p[i]).min(1.0);
            result[i] = previous;
        }
    }
    if method != HOLM {
        let offset = if method == GROUPED { n } else { 0 };
        let mut previous = 1.0_f64;
        for (rank, &i) in order.iter().enumerate().rev() {
            let position = (rank + 1) as f64;
            let adjusted = if method == GROUPED {
                p[i] * n as f64 / position
            } else {
                p[i] / (position / n as f64)
            };
            if adjusted < previous {
                previous = adjusted;
            }
            result[offset + i] = previous;
        }
    }
    0
}

/// # Safety
/// The caller guarantees aligned readable input buffers and writable output of length k.
#[no_mangle]
pub unsafe extern "C" fn arboris_type2_percentiles(
    data: *const f64,
    n: usize,
    percentages: *const u8,
    k: usize,
    out: *mut f64,
) -> i32 {
    if data.is_null() || percentages.is_null() || out.is_null() || n == 0 {
        return 1;
    }
    let input = slice::from_raw_parts(data, n);
    let probs = slice::from_raw_parts(percentages, k);
    if input.iter().any(|x| !x.is_finite()) || probs.iter().any(|&p| p > 100) {
        return 1;
    }
    let mut sorted = input.to_vec();
    sorted.sort_unstable_by(f64::total_cmp);
    for (slot, &p) in slice::from_raw_parts_mut(out, k).iter_mut().zip(probs) {
        let pos = (n as u128) * u128::from(p);
        let i = (pos / 100) as usize;
        *slot = match p {
            0 => sorted[0],
            100 => sorted[n - 1],
            _ if pos % 100 == 0 => sorted[i - 1].midpoint(sorted[i]),
            _ => sorted[i],
        };
    }
    0
}

fn exact_u_tail(small: usize, large: usize, limit: usize) -> f64 {
    let mut counts = vec![0_u128; limit + 1];
    counts[0] = 1;
    let mut total = 1_u128;
    for i in 1..=small {
        for j in i..=limit {
            counts[j] += counts[j - i];
        }
        for j in (large + i..=limit).rev() {
            counts[j] -= counts[j - large - i];
        }
        total = total * (large + i) as u128 / i as u128;
    }
    (2. * counts.iter().sum::<u128>() as f64 / total as f64).min(1.)
}

/// # Safety
/// data has n entries, sizes has groups entries and out has three writable f64 entries.
/// Output is statistic, tail argument and tail kind (0 exact p, 1 normal z, 2 chi-square).
#[no_mangle]
pub unsafe extern "C" fn arboris_group_rank_test(
    data: *const f64,
    n: usize,
    sizes: *const usize,
    groups: usize,
    out: *mut f64,
) -> i32 {
    group_rank_test(data, n, sizes, groups, out, groups == 2)
}

/// # Safety
/// Same buffer requirements as arboris_group_rank_test. Compute H even for two groups.
#[no_mangle]
pub unsafe extern "C" fn arboris_kruskal_wallis(
    data: *const f64,
    n: usize,
    sizes: *const usize,
    groups: usize,
    out: *mut f64,
) -> i32 {
    group_rank_test(data, n, sizes, groups, out, false)
}

unsafe fn group_rank_test(
    data: *const f64,
    n: usize,
    sizes: *const usize,
    groups: usize,
    out: *mut f64,
    mann_whitney: bool,
) -> i32 {
    if data.is_null()
        || sizes.is_null()
        || out.is_null()
        || groups < 2
        || groups > n
        || n > 1_000_000
    {
        return 1;
    }
    let sizes = slice::from_raw_parts(sizes, groups);
    if sizes.iter().any(|&s| s == 0)
        || sizes.iter().try_fold(0usize, |a, &s| a.checked_add(s)) != Some(n)
    {
        return 1;
    }
    let values = slice::from_raw_parts(data, n);
    if values.iter().any(|x| !x.is_finite()) {
        return 1;
    }
    let mut pooled = Vec::with_capacity(n);
    let mut start = 0;
    for (group, &size) in sizes.iter().enumerate() {
        pooled.extend(
            values[start..start + size]
                .iter()
                .map(|&value| (value, group)),
        );
        start += size;
    }
    pooled.sort_unstable_by(|a, b| a.0.total_cmp(&b.0));
    let mut doubled = vec![0_i64; groups];
    let mut tie_mass = 0_u128;
    let mut lo = 0;
    while lo < n {
        let mut hi = lo + 1;
        while hi < n && pooled[hi].0 == pooled[lo].0 {
            hi += 1;
        }
        let t = (hi - lo) as u128;
        tie_mass += t * t * t - t;
        for &(_, g) in &pooled[lo..hi] {
            doubled[g] += (lo + 1 + hi) as i64;
        }
        lo = hi;
    }
    let count = n as u128;
    let mass = count * count * count - count;
    let correction = (mass - tie_mass) as f64 / mass as f64;
    let result = if mann_whitney {
        let (a, b) = (sizes[0], sizes[1]);
        let u = (doubled[0] - (a as i64) * (a as i64 + 1)) as f64 / 2.;
        let ab = (a as f64) * (b as f64);
        if tie_mass == 0 && a.min(b) <= 8 {
            if ab > 65536. {
                return 3;
            }
            [
                u,
                exact_u_tail(a.min(b), a.max(b), u.min(ab - u) as usize),
                0.,
            ]
        } else if correction == 0. {
            [u, 1., 0.]
        } else {
            let sd = (ab * (n + 1) as f64 * correction / 12.).sqrt();
            [u, ((u - ab * 0.5).abs() - 0.5).max(0.) / sd, 1.]
        }
    } else {
        if correction == 0. {
            return 2;
        }
        let sum = doubled
            .iter()
            .zip(sizes)
            .map(|(&r, &s)| {
                let centered = (r - (s as i64) * (n + 1) as i64) as f64;
                centered * centered / s as f64
            })
            .sum::<f64>();
        let h = 3. * sum / (n as f64 * (n + 1) as f64 * correction);
        [h, h, 2.]
    };
    slice::from_raw_parts_mut(out, 3).copy_from_slice(&result);
    0
}
