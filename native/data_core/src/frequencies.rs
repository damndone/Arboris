use crate::numeric_key;
use std::cmp::Reverse;
use std::collections::{hash_map::Entry, BinaryHeap, HashMap};
use std::slice;

/// # Safety
/// Codes, timestamps and states address rows aligned 64-bit elements. The disjoint
/// output has groups writable records of baseline, first change, first one and reversal.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_binary_paths(
    codes: *const usize,
    times: *const u64,
    states: *const f64,
    rows: usize,
    floating: u8,
    output: *mut [f64; 4],
    groups: usize,
) -> i32 {
    if codes.is_null()
        || !codes.is_aligned()
        || times.is_null()
        || !times.is_aligned()
        || states.is_null()
        || !states.is_aligned()
        || output.is_null()
        || !output.is_aligned()
        || groups > rows
        || rows > isize::MAX as usize / 32
        || floating > 1
    {
        return -1;
    }
    let codes = slice::from_raw_parts(codes, rows);
    let times = slice::from_raw_parts(times, rows);
    let states = slice::from_raw_parts(states, rows);
    let time = |i: usize| {
        if i == rows {
            f64::NAN
        } else if floating == 1 {
            f64::from_bits(times[i])
        } else {
            times[i] as i64 as f64
        }
    };
    let before = |i: usize, j: usize| {
        if floating == 1 {
            time(i) < time(j)
        } else {
            (times[i] as i64) < times[j] as i64
        }
    };
    let mut bounds = vec![[rows; 3]; groups];
    for (i, (&code, &state)) in codes.iter().zip(states).enumerate() {
        let Some(group) = bounds.get_mut(code) else {
            return -1;
        };
        if !time(i).is_finite() || (state != 0.0 && state != 1.0) {
            return 1;
        }
        let first = &mut group[state as usize];
        if *first == rows || before(i, *first) {
            *first = i
        }
        if state == 0.0 && (group[2] == rows || before(group[2], i)) {
            group[2] = i
        }
    }
    let output = slice::from_raw_parts_mut(output, groups);
    for (record, [zero, one, last_zero]) in output.iter_mut().zip(bounds) {
        if zero == rows && one == rows {
            return -1;
        }
        let baseline = zero == rows || (one != rows && before(one, zero));
        let reversed = one != rows && last_zero != rows && before(one, last_zero);
        *record = [
            baseline as u8 as f64,
            time(if baseline { zero } else { one }),
            time(one),
            reversed as u8 as f64,
        ];
    }
    0
}

/// # Safety
/// Both arrays provide rows writable aligned elements and are disjoint.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_finite_labels(
    values: *mut f64,
    rows: usize,
    replacement: f64,
    counts: *mut usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || counts.is_null()
        || !counts.is_aligned()
        || rows > isize::MAX as usize / 8
    {
        return -1;
    }
    let counts = slice::from_raw_parts_mut(counts, rows);
    counts.fill(0);
    let mut first = HashMap::new();
    for (i, value) in slice::from_raw_parts_mut(values, rows)
        .iter_mut()
        .enumerate()
    {
        if value.is_finite() {
            let key = if *value == 0.0 { 0 } else { value.to_bits() };
            counts[*first.entry(key).or_insert(i)] += 1;
        } else {
            *value = replacement;
        }
    }
    0
}

/// # Safety
/// Values and weights address rows aligned 64-bit entries. The disjoint output
/// has limit + 1 aligned pairs: (distinct, valid weight), then (first row, weight).
#[no_mangle]
pub unsafe extern "C" fn arboris_data_weighted_frequencies(
    values: *const u64,
    weights: *const i64,
    rows: usize,
    floating: u8,
    output: *mut [i64; 2],
    limit: usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || weights.is_null()
        || !weights.is_aligned()
        || rows > isize::MAX as usize / 8
        || floating > 1
        || output.is_null()
        || !output.is_aligned()
        || limit >= isize::MAX as usize / 16
    {
        return -1;
    }
    let mut counts = HashMap::new();
    let mut valid = 0i64;
    let values = slice::from_raw_parts(values, rows);
    let weights = slice::from_raw_parts(weights, rows);
    for (index, (&bits, &weight)) in values.iter().zip(weights).enumerate().rev() {
        if weight < 0 {
            return -1;
        }
        let Some(key) = numeric_key(bits, floating == 1) else {
            continue;
        };
        let Some(next) = valid.checked_add(weight) else {
            return -1;
        };
        valid = next;
        match counts.entry(key) {
            Entry::Occupied(mut entry) => {
                let (first, total) = entry.get_mut();
                *first = index;
                *total += weight;
            }
            Entry::Vacant(entry) if weight > 0 => {
                entry.insert((index, weight));
            }
            _ => {}
        }
    }
    let mut ranked = BinaryHeap::new();
    let mut distinct = 0;
    for (first, count) in counts.into_values() {
        distinct += 1;
        let key = (Reverse(count), first);
        if ranked.len() < limit {
            ranked.push(key);
        } else if let Some(mut worst) = ranked.peek_mut() {
            if key < *worst {
                *worst = key;
            }
        }
    }
    let output = slice::from_raw_parts_mut(output, limit + 1);
    output[0] = [distinct, valid];
    for (slot, (Reverse(count), first)) in output[1..].iter_mut().zip(ranked.into_sorted_vec()) {
        *slot = [first as i64, count];
    }
    0
}

/// # Safety
/// Both inputs address rows aligned 64-bit entries. The disjoint aligned output
/// is a square i64 matrix of side length side. First row and column store
/// one-based source positions for the corresponding labels.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_crosstab(
    left: *const u64,
    right: *const u64,
    rows: usize,
    left_float: u8,
    right_float: u8,
    output: *mut i64,
    side: usize,
) -> i32 {
    arboris_data_selected_crosstab(
        left,
        right,
        rows,
        left_float,
        right_float,
        output,
        side,
        std::ptr::null(),
    )
}

/// # Safety
/// The table and column buffers satisfy arboris_data_crosstab. A non-null
/// selection addresses one readable byte per row, disjoint from output.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_selected_crosstab(
    left: *const u64,
    right: *const u64,
    rows: usize,
    left_float: u8,
    right_float: u8,
    output: *mut i64,
    side: usize,
    selection: *const u8,
) -> i32 {
    if left.is_null()
        || !left.is_aligned()
        || right.is_null()
        || !right.is_aligned()
        || rows > isize::MAX as usize / 8
        || left_float > 1
        || right_float > 1
        || output.is_null()
        || !output.is_aligned()
        || side == 0
        || side > isize::MAX as usize / 8 / side
    {
        return -1;
    }
    let left = slice::from_raw_parts(left, rows);
    let right = slice::from_raw_parts(right, rows);
    let selection = (!selection.is_null()).then(|| slice::from_raw_parts(selection, rows));
    let table = slice::from_raw_parts_mut(output, side * side);
    table.fill(0);
    let mut row_labels = HashMap::new();
    let mut column_labels = HashMap::new();
    for (source, (&x, &y)) in left.iter().zip(right).enumerate() {
        if selection.is_some_and(|keep| keep[source] == 0) {
            continue;
        }
        let (Some(a), Some(b)) = (
            numeric_key(x, left_float == 1),
            numeric_key(y, right_float == 1),
        ) else {
            continue;
        };
        let next_row = row_labels.len() + 1;
        let next_col = column_labels.len() + 1;
        let row = *row_labels.entry(a).or_insert(next_row);
        let col = *column_labels.entry(b).or_insert(next_col);
        if row >= side || col >= side {
            return 1;
        }
        if row == next_row {
            table[row * side] = source as i64 + 1;
        }
        if col == next_col {
            table[col] = source as i64 + 1;
        }
        table[row * side + col] += 1;
    }
    0
}

/// Count distinct nonmissing groups and their minimum and maximum observed sizes.
/// # Safety
/// Keys points to rows aligned 64-bit elements. An optional observed column
/// points to rows aligned doubles. Output holds three disjoint aligned counts.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_sizes(
    keys: *const u64,
    rows: usize,
    floating: u8,
    observed: *const f64,
    max_groups: usize,
    output: *mut usize,
) -> i32 {
    if keys.is_null()
        || !keys.is_aligned()
        || rows > isize::MAX as usize / 8
        || floating > 1
        || (!observed.is_null() && !observed.is_aligned())
        || output.is_null()
        || !output.is_aligned()
    {
        return -1;
    }
    let observed = (!observed.is_null()).then(|| slice::from_raw_parts(observed, rows));
    let mut sizes = HashMap::new();
    for (row, &bits) in slice::from_raw_parts(keys, rows).iter().enumerate() {
        if let Some(key) = numeric_key(bits, floating == 1) {
            *sizes.entry(key).or_insert(0usize) +=
                usize::from(observed.is_none_or(|column| !column[row].is_nan()));
            if sizes.len() > max_groups {
                return 1;
            }
        }
    }
    let mut result = [sizes.len(), if sizes.is_empty() { 0 } else { rows }, 0];
    for count in sizes.into_values() {
        result[1] = result[1].min(count);
        result[2] = result[2].max(count);
    }
    slice::from_raw_parts_mut(output, 3).copy_from_slice(&result);
    0
}

/// # Safety
/// Values addresses rows aligned doubles. The disjoint output holds nine aligned
/// words: seven counts or indices, then absolute maximum and nonzero minimum bits.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_finite_series(
    values: *const f64,
    rows: usize,
    output: *mut u64,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || output.is_null()
        || !output.is_aligned()
        || rows > isize::MAX as usize / 8
    {
        return -1;
    }
    let (mut first, mut stop, mut gap) = (rows, rows, rows);
    let (mut count, mut infinite, mut zeros, mut negatives) = (0u64, 0u64, 0u64, 0u64);
    let (mut maximum, mut minimum) = (0.0_f64, f64::INFINITY);
    for (i, &value) in slice::from_raw_parts(values, rows).iter().enumerate() {
        if !value.is_finite() {
            infinite += value.is_infinite() as u64;
            if count > 0 && gap == rows {
                gap = i
            }
            continue;
        }
        first = first.min(i);
        stop = i + 1;
        count += 1;
        if value == 0.0 {
            zeros += 1;
        } else {
            negatives += (value < 0.0) as u64;
            maximum = maximum.max(value.abs());
            minimum = minimum.min(value.abs());
        }
    }
    if gap >= stop {
        gap = rows
    }
    slice::from_raw_parts_mut(output, 9).copy_from_slice(&[
        count,
        first as u64,
        stop as u64,
        gap as u64,
        infinite,
        zeros,
        negatives,
        maximum.to_bits(),
        minimum.to_bits(),
    ]);
    0
}

/// First row, group size and one within-group change flag per value column.
/// # Safety
/// Codes address rows aligned words. Each column descriptor holds a pointer to
/// rows aligned 64-bit entries and a floating flag. Output has (width+2)*groups
/// writable words disjoint from all inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_variation(
    codes: *const usize,
    rows: usize,
    columns: *const [usize; 2],
    width: usize,
    groups: usize,
    output: *mut usize,
) -> i32 {
    if codes.is_null()
        || !codes.is_aligned()
        || columns.is_null()
        || !columns.is_aligned()
        || output.is_null()
        || !output.is_aligned()
        || rows > isize::MAX as usize / 8
        || groups == 0
        || groups > rows
        || width == 0
        || width > isize::MAX as usize / 16
        || groups > isize::MAX as usize / 8 / (width + 2)
    {
        return -1;
    }
    let codes = slice::from_raw_parts(codes, rows);
    let output = slice::from_raw_parts_mut(output, groups * (width + 2));
    output.fill(0);
    let (first, rest) = output.split_at_mut(groups);
    let (sizes, flags) = rest.split_at_mut(groups);
    for (row, &code) in codes.iter().enumerate() {
        if code >= groups {
            return -1;
        }
        if sizes[code] == 0 {
            first[code] = row;
        }
        sizes[code] += 1;
    }
    if sizes.contains(&0) {
        return -1;
    }
    for (&[address, floating], changes) in slice::from_raw_parts(columns, width)
        .iter()
        .zip(flags.chunks_exact_mut(groups))
    {
        let values = address as *const u64;
        if values.is_null() || !values.is_aligned() || floating > 1 {
            return -1;
        }
        let values = slice::from_raw_parts(values, rows);
        for (row, &code) in codes.iter().enumerate() {
            if row != first[code] && changes[code] == 0 {
                changes[code] = usize::from(
                    numeric_key(values[row], floating == 1)
                        != numeric_key(values[first[code]], floating == 1),
                );
            }
        }
    }
    0
}
