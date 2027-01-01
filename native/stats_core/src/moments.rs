//! Centred power sums. Means and sums carry a second double, so large offsets do not cancel.
use std::slice;

/// An unevaluated sum of two doubles.
#[derive(Clone, Copy, Default)]
struct Pair {
    high: f64,
    low: f64,
}

fn exact_sum(a: f64, b: f64) -> Pair {
    let high = a + b;
    let from_b = high - a;
    Pair {
        high,
        low: (a - (high - from_b)) + (b - from_b),
    }
}

impl Pair {
    fn add(self, value: f64) -> Self {
        let sum = exact_sum(self.high, value);
        let high = sum.high + (sum.low + self.low);
        Self {
            high,
            low: (sum.high - high) + (sum.low + self.low),
        }
    }

    fn over(self, count: f64) -> Self {
        let high = self.high / count;
        let left = high.mul_add(-count, self.high) + self.low;
        exact_sum(high, left / count)
    }

    fn below(self, value: f64) -> f64 {
        let difference = exact_sum(value, -self.high);
        difference.high + (difference.low - self.low)
    }

    fn value(self) -> f64 {
        self.high + self.low
    }
}

fn total(values: impl Iterator<Item = f64>) -> Pair {
    values.fold(Pair::default(), Pair::add)
}

fn mean(values: &[f64]) -> Pair {
    total(values.iter().copied()).over(values.len() as f64)
}

/// The power of two just below the largest deviation, or one for a constant sample. Powers of
/// deviations in this unit neither overflow nor vanish.
fn unit(values: &[f64], centre: Pair) -> f64 {
    let largest = values
        .iter()
        .fold(0.0, |most: f64, &value| most.max(centre.below(value).abs()));
    if largest == 0.0 {
        1.0
    } else if largest < f64::MIN_POSITIVE {
        f64::from_bits(1)
    } else {
        f64::from_bits(largest.to_bits() & f64::INFINITY.to_bits())
    }
}

/// # Safety
/// Data has the total of sizes entries, sizes has groups positive entries, and out has six
/// doubles for each group, disjoint from the inputs. They are the mean in two parts, a unit, and
/// the sums of the second, third and fourth powers of the deviations measured in that unit.
/// Returns 1 for invalid or nonfinite input and 2 when a sum leaves the double range.
#[no_mangle]
pub unsafe extern "C" fn arboris_group_moments(
    data: *const f64,
    n: usize,
    sizes: *const usize,
    groups: usize,
    out: *mut f64,
) -> i32 {
    if data.is_null() || sizes.is_null() || out.is_null() || groups > n {
        return 1;
    }
    let mut rest = slice::from_raw_parts(data, n);
    let sizes = slice::from_raw_parts(sizes, groups);
    let covered = sizes
        .iter()
        .try_fold(0usize, |sum, &size| sum.checked_add(size));
    if covered != Some(n) || sizes.contains(&0) || rest.iter().any(|value| !value.is_finite()) {
        return 1;
    }
    let out = slice::from_raw_parts_mut(out, groups * 6);
    for (&size, slot) in sizes.iter().zip(out.chunks_exact_mut(6)) {
        let (sample, later) = rest.split_at(size);
        rest = later;
        let centre = mean(sample);
        let unit = unit(sample, centre);
        let mut powers = [Pair::default(); 3];
        for &value in sample {
            let deviation = centre.below(value) / unit;
            let square = deviation * deviation;
            powers[0] = powers[0].add(square);
            powers[1] = powers[1].add(square * deviation);
            powers[2] = powers[2].add(square * square);
        }
        slot[0] = centre.high;
        slot[1] = centre.low;
        slot[2] = unit;
        for (cell, power) in slot[3..].iter_mut().zip(powers) {
            *cell = power.value();
        }
        if slot.iter().any(|value| !value.is_finite()) {
            return 2;
        }
    }
    0
}

/// # Safety
/// X and y have n doubles each. Out has three doubles disjoint from them, the sums of squared
/// deviations of x and of y and the sum of their products, each variable in a unit of its own.
/// Statuses as for the group moments.
#[no_mangle]
pub unsafe extern "C" fn arboris_centred_products(
    x: *const f64,
    y: *const f64,
    n: usize,
    out: *mut f64,
) -> i32 {
    if x.is_null() || y.is_null() || out.is_null() || n == 0 {
        return 1;
    }
    let (x, y) = (slice::from_raw_parts(x, n), slice::from_raw_parts(y, n));
    if x.iter().chain(y).any(|value| !value.is_finite()) {
        return 1;
    }
    let centres = (mean(x), mean(y));
    let units = (unit(x, centres.0), unit(y, centres.1));
    let mut sums = [Pair::default(); 3];
    for (&a, &b) in x.iter().zip(y) {
        let (a, b) = (centres.0.below(a) / units.0, centres.1.below(b) / units.1);
        for (sum, product) in sums.iter_mut().zip([a * a, b * b, a * b]) {
            *sum = sum.add(product);
        }
    }
    let out = slice::from_raw_parts_mut(out, 3);
    for (cell, sum) in out.iter_mut().zip(sums) {
        *cell = sum.value();
    }
    if out.iter().all(|value| value.is_finite()) {
        0
    } else {
        2
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_large_offset_leaves_the_spread_untouched() {
        let sample = [1e15 + 1.0, 1e15 + 2.0, 1e15 + 3.0, 1e15 + 6.0];
        let mut out = [0.0; 6];
        let status = unsafe { arboris_group_moments(sample.as_ptr(), 4, &4, 1, out.as_mut_ptr()) };
        assert_eq!((status, out), (0, [1e15 + 3.0, 0.0, 2.0, 3.5, 2.25, 6.125]));
    }

    #[test]
    fn identical_values_have_no_spread() {
        for value in [0.1, -1e300, 5e-324] {
            let sample = [value; 7];
            assert!(sample
                .iter()
                .all(|&entry| mean(&sample).below(entry) == 0.0));
        }
    }
}
