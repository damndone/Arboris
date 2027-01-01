//! Grouped statistics that skip missing values and never wrap or round an integer in silence.
use crate::row_groups::{hash_row, RowIndex};
use crate::table::{borrow_columns, Column, ColumnView, Key};
use std::cmp::Ordering;
use std::slice;

const SUM: u8 = 0;
const MEAN: u8 = 1;
const MEDIAN: u8 = 2;
const DEVIATION: u8 = 3;
const EXACT_INTEGER: i128 = 1 << 53;

/// The quotient rounded once to the nearest double.
fn ratio(total: i128, count: usize) -> f64 {
    let magnitude = total.unsigned_abs();
    if magnitude == 0 {
        return 0.0;
    }
    let shift = magnitude.leading_zeros() - 1;
    let scaled = magnitude << shift;
    let divisor = count as u128;
    let quotient = (scaled / divisor) | u128::from(!scaled.is_multiple_of(divisor));
    let value = quotient as f64 * 0.5f64.powi(shift as i32);
    if total < 0 {
        -value
    } else {
        value
    }
}

fn compensated_sum(values: &[f64]) -> f64 {
    let (mut total, mut carry) = (0.0, 0.0);
    for value in values {
        let corrected = value - carry;
        let next = total + corrected;
        carry = next - total - corrected;
        if f64::is_nan(carry) {
            carry = 0.0;
        }
        total = next;
    }
    total
}

/// Welford's update with one rounding for each product and addition.
fn sample_deviation(values: impl ExactSizeIterator<Item = f64>) -> f64 {
    let count = values.len();
    let (mut mean, mut squares) = (0.0, 0.0);
    for (seen, value) in values.enumerate() {
        let before = mean;
        mean += (value - before) / (seen + 1) as f64;
        squares = f64::mul_add(value - mean, value - before, squares);
    }
    if count < 2 {
        f64::NAN
    } else {
        (squares / (count - 1) as f64).sqrt()
    }
}

/// The middle values of an odd or even number of observations.
fn middle<T: Copy>(values: &mut [T], compare: impl Fn(&T, &T) -> Ordering) -> (T, T) {
    let half = values.len() / 2;
    let odd = values.len() % 2 == 1;
    let (below, &mut upper, _) = values.select_nth_unstable_by(half, &compare);
    if odd {
        return (upper, upper);
    }
    let lower = below.iter().copied().max_by(&compare).unwrap_or(upper);
    (lower, upper)
}

fn midpoint(low: f64, high: f64) -> f64 {
    let total = low + high;
    if total.is_infinite() && low.is_finite() && high.is_finite() {
        low / 2.0 + high / 2.0
    } else {
        total / 2.0
    }
}

fn real_statistic(values: &mut [f64], function: u8) -> f64 {
    match function {
        SUM => compensated_sum(values),
        _ if values.is_empty() => f64::NAN,
        MEAN => compensated_sum(values) / values.len() as f64,
        MEDIAN => {
            let (low, high) = middle(values, f64::total_cmp);
            midpoint(low, high)
        }
        _ => sample_deviation(values.iter().copied()),
    }
}

fn integer_statistic(values: &mut [i128], function: u8) -> f64 {
    match function {
        _ if values.is_empty() => f64::NAN,
        MEAN => ratio(values.iter().sum(), values.len()),
        MEDIAN => {
            let (low, high) = middle(values, i128::cmp);
            ratio(low + high, 2)
        }
        _ => {
            let exact = values.iter().all(|value| value.abs() <= EXACT_INTEGER);
            let origin = if exact { 0 } else { values[0] };
            sample_deviation(values.iter().map(|value| (value - origin) as f64))
        }
    }
}

/// Present rows of each group, in row order.
fn members(column: &Column, codes: &[usize], groups: usize) -> Option<(Vec<usize>, Vec<usize>)> {
    if codes.iter().any(|&code| code >= groups) {
        return None;
    }
    let mut offsets = vec![0; groups + 1];
    for (row, &code) in codes.iter().enumerate() {
        let present = usize::from(column.key(row) != Key::Missing);
        offsets[code + 1] += present;
    }
    for group in 0..groups {
        offsets[group + 1] += offsets[group];
    }
    let mut rows = vec![0; offsets[groups]];
    let mut next = offsets.clone();
    for (row, &code) in codes.iter().enumerate() {
        if column.key(row) != Key::Missing {
            rows[next[code]] = row;
            next[code] += 1;
        }
    }
    Some((rows, offsets))
}

unsafe fn grouped<'a>(
    column: *const ColumnView,
    rows: usize,
    codes: *const usize,
    groups: usize,
) -> Option<(Column<'a>, &'a [usize])> {
    let column = borrow_columns(column, 1, rows)?.pop()?;
    if codes.is_null() || !codes.is_aligned() || groups > rows {
        return None;
    }
    Some((column, slice::from_raw_parts(codes, rows)))
}

/// # Safety
/// Column addresses one numeric descriptor covering rows, and codes rows group numbers below
/// groups. Output and counts address groups aligned 64-bit slots, disjoint from the inputs.
/// Integer columns give sums as the bits of a 64-bit integer of the column's kind. Everything
/// else is a double. Returns the number of groups whose integer sum does not fit, or -1.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_statistic(
    column: *const ColumnView,
    rows: usize,
    codes: *const usize,
    groups: usize,
    function: u8,
    output: *mut u64,
    counts: *mut usize,
) -> i64 {
    let Some((column, codes)) = grouped(column, rows, codes, groups) else {
        return -1;
    };
    if output.is_null()
        || !output.is_aligned()
        || counts.is_null()
        || !counts.is_aligned()
        || function > DEVIATION
        || column.is_text()
    {
        return -1;
    }
    let Some((order, offsets)) = members(&column, codes, groups) else {
        return -1;
    };
    let output = slice::from_raw_parts_mut(output, groups);
    let counts = slice::from_raw_parts_mut(counts, groups);
    let mut overflowed = 0;
    let (mut integers, mut reals) = (Vec::new(), Vec::new());
    for group in 0..groups {
        let present = &order[offsets[group]..offsets[group + 1]];
        counts[group] = present.len();
        output[group] = if column.is_real() {
            reals.clear();
            reals.extend(present.iter().map(|&row| column.real(row)));
            real_statistic(&mut reals, function).to_bits()
        } else {
            integers.clear();
            integers.extend(present.iter().map(|&row| column.integer(row)));
            if function == SUM {
                let total: i128 = integers.iter().sum();
                column.fit(total).unwrap_or_else(|| {
                    overflowed += 1;
                    0
                })
            } else {
                integer_statistic(&mut integers, function).to_bits()
            }
        };
    }
    overflowed
}

/// # Safety
/// Column addresses one descriptor covering rows, and codes rows group numbers below groups.
/// Output addresses groups aligned positions disjoint from the inputs. It receives the first row
/// that holds each group's smallest or largest value, or -1 for a group with no value.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_extremes(
    column: *const ColumnView,
    rows: usize,
    codes: *const usize,
    groups: usize,
    largest: u8,
    output: *mut isize,
) -> i32 {
    let Some((column, codes)) = grouped(column, rows, codes, groups) else {
        return -1;
    };
    if output.is_null() || !output.is_aligned() || largest > 1 {
        return -1;
    }
    let better = if largest == 1 {
        Ordering::Greater
    } else {
        Ordering::Less
    };
    let output = slice::from_raw_parts_mut(output, groups);
    output.fill(-1);
    for (row, &code) in codes.iter().enumerate() {
        let Some(slot) = output.get_mut(code) else {
            return -1;
        };
        let key = column.key(row);
        if key != Key::Missing && (*slot < 0 || key.compare(&column.key(*slot as usize)) == better)
        {
            *slot = row as isize;
        }
    }
    0
}

/// # Safety
/// Column addresses one descriptor covering rows, and codes rows group numbers below groups.
/// Output addresses groups aligned positions disjoint from the inputs. It receives the first row
/// of each group's most frequent value, the smallest one among ties, or -1 without a value.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_modes(
    column: *const ColumnView,
    rows: usize,
    codes: *const usize,
    groups: usize,
    output: *mut isize,
) -> i32 {
    let Some((column, codes)) = grouped(column, rows, codes, groups) else {
        return -1;
    };
    if output.is_null() || !output.is_aligned() || codes.iter().any(|&code| code >= groups) {
        return -1;
    }
    let mut index = RowIndex::new();
    let mut distinct: Vec<(usize, usize)> = Vec::new();
    for (row, &code) in codes.iter().enumerate() {
        let key = column.key(row);
        if key == Key::Missing {
            continue;
        }
        let hash = hash_row(slice::from_ref(&column), row) ^ (code as u64).rotate_left(32);
        let same = |entry: usize| {
            let (first, _) = distinct[entry];
            codes[first] == code && column.key(first) == key
        };
        match index.insert(hash, distinct.len(), same) {
            Some(entry) => distinct[entry].1 += 1,
            None => distinct.push((row, 1)),
        }
    }
    let output = slice::from_raw_parts_mut(output, groups);
    output.fill(-1);
    let mut most = vec![0; groups];
    for (row, count) in distinct {
        let code = codes[row];
        let smaller = || {
            column
                .key(row)
                .compare(&column.key(output[code] as usize))
                .is_lt()
        };
        if count > most[code] || (count == most[code] && smaller()) {
            most[code] = count;
            output[code] = row as isize;
        }
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn integer_ratios_are_rounded_once() {
        assert_eq!(ratio(1, 3), 1.0 / 3.0);
        assert_eq!(ratio(-10, 4), -2.5);
        assert_eq!(ratio(0, 7), 0.0);
        assert_eq!(ratio((1 << 54) + 2, 2), ((1u64 << 53) as f64));
        assert_eq!(ratio((1 << 54) + 6, 2), ((1u64 << 53) + 4) as f64);
        assert_eq!(ratio(i128::from(i64::MIN) * 3, 3), i64::MIN as f64);
    }

    #[test]
    fn middles_and_midpoints() {
        assert_eq!(middle(&mut [3, 1, 2], i32::cmp), (2, 2));
        assert_eq!(middle(&mut [4, 1, 3, 2], i32::cmp), (2, 3));
        assert_eq!(midpoint(f64::MAX, f64::MAX), f64::MAX);
        assert!(midpoint(f64::NEG_INFINITY, f64::INFINITY).is_nan());
    }
}
