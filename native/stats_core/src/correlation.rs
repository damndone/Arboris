use std::slice;

#[derive(Default)]
struct Ties {
    pairs: i64,
    triples: f64,
    variance: f64,
}

impl Ties {
    fn add(&mut self, size: usize) {
        let t = size as i64;
        let product = t * (t - 1);
        self.pairs += product / 2;
        self.triples += product as f64 * (t - 2) as f64;
        self.variance += product as f64 * (2 * t + 5) as f64;
    }
}

fn order(values: &[f64]) -> Vec<usize> {
    let mut indices: Vec<usize> = (0..values.len()).collect();
    indices.sort_unstable_by(|&a, &b| values[a].total_cmp(&values[b]));
    indices
}

fn end_tie(values: &[f64], order: &[usize], lo: usize) -> usize {
    let mut hi = lo + 1;
    while hi < order.len() && values[order[hi]] == values[order[lo]] {
        hi += 1;
    }
    hi
}

struct Counts(Vec<i64>);
impl Counts {
    fn prefix(&self, mut index: usize) -> i64 {
        let mut count = 0;
        while index > 0 {
            count += self.0[index];
            index &= index - 1;
        }
        count
    }
    fn add(&mut self, mut index: usize) {
        while index < self.0.len() {
            self.0[index] += 1;
            index += index & index.wrapping_neg();
        }
    }
}

fn prepare_y_ranks(y: &[f64]) -> (Vec<(usize, i64)>, Ties, Counts) {
    let n = y.len();
    let mut yranks = vec![(0usize, 0i64); n];
    let mut yt = Ties::default();
    let yorder = order(y);
    let mut groups = 0;
    let mut lo = 0;
    while lo < n {
        let hi = end_tie(y, &yorder, lo);
        groups += 1;
        yt.add(hi - lo);
        let centered = (lo + hi) as i64 - n as i64;
        for &row in &yorder[lo..hi] {
            yranks[row] = (groups, centered);
        }
        lo = hi;
    }
    drop(yorder);
    (yranks, yt, Counts(vec![0; groups + 1]))
}

fn exact_p(n: usize, tail: usize) -> f64 {
    if n > 33 {
        let mut p = if tail == 0 { 2. } else { 2. * n as f64 };
        for k in 2..=n {
            p /= k as f64;
            if p == 0. {
                break;
            }
        }
        return p;
    }
    let mut counts = vec![0_u128; tail + 1];
    counts[0] = 1;
    let mut total = 1_u128;
    for k in 2..=n {
        let mut window = 0_u128;
        let mut next = Vec::with_capacity(tail + 1);
        for (j, &count) in counts.iter().enumerate() {
            window += count;
            if j >= k {
                window -= counts[j - k];
            }
            next.push(window);
        }
        counts = next;
        total *= k as u128;
    }
    (2. * counts.iter().sum::<u128>() as f64 / total as f64).min(1.)
}

/// # Safety
/// x and y each contain n readable aligned f64 values. out has four writable f64s:
/// Spearman rho, Kendall tau-b, Kendall p (exact) or |z|, and 0 (exact) or 1 (normal).
#[no_mangle]
pub unsafe extern "C" fn arboris_rank_correlations(
    x: *const f64,
    y: *const f64,
    n: usize,
    out: *mut f64,
) -> i32 {
    if x.is_null() || y.is_null() || out.is_null() || !(3..=1_000_000).contains(&n) {
        return 1;
    }
    let x = slice::from_raw_parts(x, n);
    let y = slice::from_raw_parts(y, n);
    if x.iter().chain(y).any(|v| !v.is_finite()) {
        return 1;
    }
    let (yranks, yt, mut counts) = prepare_y_ranks(y);
    let xorder = order(x);
    let mut xt = Ties::default();
    let (mut xx, mut yy, mut xy) = (0_i64, 0_i64, 0_i64);
    let mut score = 0_i64;
    let mut lo = 0;
    while lo < n {
        let hi = end_tie(x, &xorder, lo);
        xt.add(hi - lo);
        let dx = (lo + hi) as i64 - n as i64;
        for &row in &xorder[lo..hi] {
            let (rank, dy) = yranks[row];
            xx += dx * dx;
            yy += dy * dy;
            xy += dx * dy;
            score += counts.prefix(rank - 1) - (lo as i64 - counts.prefix(rank));
        }
        for &row in &xorder[lo..hi] {
            counts.add(yranks[row].0);
        }
        lo = hi;
    }
    if xx == 0 || yy == 0 {
        return 2;
    }
    let rho = xy as f64 / ((xx as f64) * (yy as f64)).sqrt();
    let pairs = (n as i64) * (n as i64 - 1) / 2;
    let tau = score as f64 / (((pairs - xt.pairs) as f64) * ((pairs - yt.pairs) as f64)).sqrt();
    let tail = ((pairs - score.abs()) / 2) as usize;
    let (arg, kind) = if xt.pairs == 0 && yt.pairs == 0 && (n <= 33 || tail <= 1) {
        (exact_p(n, tail), 0.)
    } else {
        let m = (2 * pairs) as f64;
        let var = (m * (2 * n + 5) as f64 - xt.variance - yt.variance) / 18.
            + 2. * (xt.pairs as f64) * (yt.pairs as f64) / m
            + xt.triples * yt.triples / (9. * m * (n - 2) as f64);
        (score.abs() as f64 / var.sqrt(), 1.)
    };
    slice::from_raw_parts_mut(out, 4).copy_from_slice(&[
        rho.clamp(-1., 1.),
        tau.clamp(-1., 1.),
        arg,
        kind,
    ]);
    0
}

#[cfg(test)]
mod tests {
    use super::prepare_y_ranks;

    #[test]
    fn counts_use_one_slot_per_y_group_plus_the_prefix_sentinel() {
        let (ranks, _, counts) = prepare_y_ranks(&[4., -0., 4., 0., -2., 4., 0.]);
        assert_eq!(counts.0.len(), 4);
        assert_eq!(
            ranks,
            [(3, 4), (2, -2), (3, 4), (2, -2), (1, -6), (3, 4), (2, -2)]
        );
    }
}
