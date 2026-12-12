//! NumPy's float64 `add.reduce`, operation for operation, so that sums round the same way.

fn pairwise(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut total = -0.0;
        for value in a {
            total += value;
        }
        total
    } else if n <= 128 {
        let mut r = [a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]];
        let blocks = n - n % 8;
        let mut i = 8;
        while i < blocks {
            for j in 0..8 {
                r[j] += a[i + j];
            }
            i += 8;
        }
        let mut total = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for value in &a[blocks..] {
            total += value;
        }
        total
    } else {
        let half = n / 2;
        let half = half - half % 8;
        pairwise(&a[..half]) + pairwise(&a[half..])
    }
}

/// `np.add.reduce` of a contiguous vector: its identity, plus the pairwise sum of all of it.
pub fn reduce(a: &[f64]) -> f64 {
    0.0 + pairwise(a)
}

pub fn mean(a: &[f64]) -> f64 {
    reduce(a) / a.len() as f64
}

/// `np.median` of a vector with no NaN and no negative zero; reorders `a`.
pub fn median(a: &mut [f64]) -> f64 {
    let n = a.len();
    let mid = n / 2;
    let (below, upper, _) = a.select_nth_unstable_by(mid, f64::total_cmp);
    let upper = *upper;
    if n % 2 == 1 {
        return upper;
    }
    let lower = below.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    (lower + upper) / 2.0
}

fn sums_without_one(values: &[f64], out: &mut [f64]) {
    let size = values.len() - 1;
    if size <= 128 {
        let mut sample = [0.0; 128];
        sample[..size].copy_from_slice(&values[1..]);
        for (index, slot) in out.iter_mut().enumerate() {
            *slot = pairwise(&sample[..size]);
            if index < size {
                sample[index] = values[index];
            }
        }
    } else {
        let half = size / 2 / 8 * 8;
        let (left, right) = out.split_at_mut(half);
        sums_without_one(&values[..=half], left);
        sums_without_one(&values[half..], right);
        let fixed_right = pairwise(&values[half + 1..]);
        let fixed_left = pairwise(&values[..half]);
        for slot in left {
            *slot += fixed_right;
        }
        for slot in right {
            *slot = fixed_left + *slot;
        }
    }
}

/// Each omitted row changes only one subtree at every NumPy pairwise split.
pub fn jackknife_means(values: &[f64], out: &mut [f64]) {
    sums_without_one(values, out);
    for slot in out {
        *slot = (0.0 + *slot) / (values.len() - 1) as f64;
    }
}

/// A deletion can only select from the middle three ranks of the original sample.
pub fn jackknife_medians(values: &[f64], out: &mut [f64]) {
    out.copy_from_slice(values);
    let (below, middle, above) = out.select_nth_unstable_by(values.len() / 2, f64::total_cmp);
    let middle = *middle;
    let lower = below.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let upper = above.iter().copied().fold(f64::INFINITY, f64::min);
    for (&value, slot) in values.iter().zip(out) {
        *slot = if values.len() % 2 == 0 {
            if value < middle { middle } else { lower }
        } else {
            let first = if value < middle { middle } else { lower };
            let second = if value > middle { middle } else { upper };
            (first + second) / 2.0
        };
    }
}

/// Apply the same pairwise tree to generated row-major matrix entries without
/// building the full product or squared-distance matrix.
pub fn weighted_pairs<const SQUARED: bool>(values: &[f64], weights: &[f64], offset: usize) -> f64 {
    let len = weights.len();
    if len > 128 {
        let half = len / 2 / 8 * 8;
        return weighted_pairs::<SQUARED>(values, &weights[..half], offset)
            + weighted_pairs::<SQUARED>(values, &weights[half..], offset + half);
    }
    let n = values.len();
    let mut row = offset / n;
    let mut col = offset % n;
    let mut products = [0.0; 128];
    for (slot, &weight) in products.iter_mut().zip(weights) {
        *slot = if SQUARED {
            let delta = values[row] - values[col];
            delta * delta * weight
        } else {
            weight * values[row] * values[col]
        };
        col += 1;
        if col == n {
            row += 1;
            col = 0;
        }
    }
    pairwise(&products[..len])
}
