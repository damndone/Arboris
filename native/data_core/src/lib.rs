//! Registered-column validity bitmaps, little-endian within each byte.
mod aggregates;
mod duplicates;
mod filters;
mod frequencies;
mod joins;
mod network;
mod numeric_csv;
mod ordering;
mod replicates;
mod row_groups;
mod score_ranks;
mod shifts;
mod table;

use std::slice;

pub fn pack_validity(valid: &[u8], bits: &mut [u8]) -> bool {
    if bits.len() != valid.len().div_ceil(8) {
        return false;
    }
    for (chunk, byte) in valid.chunks(8).zip(bits) {
        let mut packed = 0;
        for (shift, &flag) in chunk.iter().enumerate() {
            if flag > 1 {
                return false;
            }
            packed |= flag << shift;
        }
        *byte = packed;
    }
    true
}

pub fn selected_positions(bits: &[u8], rows: usize, out: Option<&mut [i64]>) -> Option<usize> {
    if bits.len() != rows.div_ceil(8) || rows > i64::MAX as usize {
        return None;
    }
    let tail = rows % 8;
    if tail != 0 && bits.last()? >> tail != 0 {
        return None;
    }
    let count = bits.iter().map(|b| b.count_ones() as usize).sum();
    if let Some(out) = out {
        if out.len() != count {
            return None;
        }
        let mut index = 0;
        for (byte_index, &byte) in bits.iter().enumerate() {
            let mut remaining = byte;
            while remaining != 0 {
                out[index] = (8 * byte_index + remaining.trailing_zeros() as usize) as i64;
                remaining &= remaining - 1;
                index += 1;
            }
        }
    }
    Some(count)
}

#[no_mangle]
pub extern "C" fn arboris_data_abi_version() -> u32 {
    1
}

/// # Safety
/// Non-null, disjoint pointers must address at least their specified lengths.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_pack(
    valid: *const u8,
    rows: usize,
    bits: *mut u8,
    len: usize,
) -> i32 {
    if valid.is_null() || bits.is_null() || rows > isize::MAX as usize || len != rows.div_ceil(8) {
        return -1;
    }
    if pack_validity(
        slice::from_raw_parts(valid, rows),
        slice::from_raw_parts_mut(bits, len),
    ) {
        0
    } else {
        -1
    }
}

/// # Safety
/// The bitmap and optional aligned i64 output must be disjoint valid buffers.
/// A null output with zero capacity queries the required number of positions.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_positions(
    bits: *const u8,
    len: usize,
    rows: usize,
    out: *mut i64,
    capacity: usize,
) -> i64 {
    if bits.is_null() || len != rows.div_ceil(8) || capacity > isize::MAX as usize / 8 {
        return -1;
    }
    let output = if out.is_null() {
        if capacity != 0 {
            return -1;
        }
        None
    } else {
        Some(slice::from_raw_parts_mut(out, capacity))
    };
    selected_positions(slice::from_raw_parts(bits, len), rows, output).map_or(-1, |n| n as i64)
}

/// Compare complete rows, retaining counts only for distinct flagged values.
fn retains_flagged(primary: &[f64], flagged: &[f64], kept: &[f64], width: usize) -> bool {
    use std::collections::HashMap;

    let mut remaining = HashMap::<Vec<u64>, isize>::new();
    let mut key = Vec::with_capacity(width);
    for (values, change, register) in [(flagged, -1, true), (primary, 1, false), (kept, -1, false)]
    {
        for row in values.chunks_exact(width) {
            key.clear();
            key.extend(row.iter().map(|&v| if v == 0.0 { 0 } else { v.to_bits() }));
            if let Some(count) = remaining.get_mut(key.as_slice()) {
                *count += change;
            } else if register && !row.iter().any(|v| v.is_nan()) {
                remaining.insert(key.clone(), -1);
            }
        }
    }
    remaining.values().any(|&count| count < 0)
}

/// # Safety
/// Inputs must be readable, aligned row-major f64 matrices of the specified dimensions.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_retains_flagged(
    primary: *const f64,
    primary_rows: usize,
    flagged: *const f64,
    flagged_rows: usize,
    kept: *const f64,
    kept_rows: usize,
    width: usize,
) -> i32 {
    for (ptr, rows) in [
        (primary, primary_rows),
        (flagged, flagged_rows),
        (kept, kept_rows),
    ] {
        if ptr.is_null()
            || !ptr.is_aligned()
            || width == 0
            || rows > isize::MAX as usize / 8 / width
        {
            return -1;
        }
    }
    if flagged_rows == 0 {
        return 0;
    }
    retains_flagged(
        slice::from_raw_parts(primary, primary_rows * width),
        slice::from_raw_parts(flagged, flagged_rows * width),
        slice::from_raw_parts(kept, kept_rows * width),
        width,
    ) as i32
}

/// # Safety
/// Input must address rows readable, aligned 64-bit integers or IEEE doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_distinct3(
    values: *const u64,
    rows: usize,
    floating: u8,
) -> i32 {
    arboris_data_distinct_limit(values, rows, floating, 3)
}

/// # Safety
/// Input must address rows readable, aligned 64-bit integers or IEEE doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_distinct_limit(
    values: *const u64,
    rows: usize,
    floating: u8,
    limit: usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || floating > 1
        || !(1..=32).contains(&limit)
    {
        return -1;
    }
    bounded_counts(
        slice::from_raw_parts(values, rows),
        floating == 1,
        limit,
        false,
    )[1] as i32
}

fn bounded_counts(values: &[u64], floating: bool, limit: usize, key_only: bool) -> [usize; 2] {
    let mut seen = [0; 32];
    let mut observed = 0;
    let mut distinct = 0;
    for &bits in values {
        let Some(key) = numeric_key(bits, floating) else {
            if key_only {
                return [0, 0];
            }
            continue;
        };
        observed += 1;
        if seen[..distinct].contains(&key) {
            if key_only {
                return [0, 0];
            }
        } else {
            seen[distinct] = key;
            distinct += 1;
            if distinct == limit {
                break;
            }
        }
    }
    [observed, distinct]
}

/// Return exact counts, or 1 for high-cardinality unordered inputs.
/// In key-only mode a zero pair denotes a missing or repeated value.
/// # Safety
/// Values cover rows aligned 64-bit elements. Output points to two disjoint aligned sizes.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_column_counts(
    values: *const u64,
    rows: usize,
    floating: u8,
    key_only: u8,
    output: *mut [usize; 2],
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || floating > 1
        || key_only > 1
        || output.is_null()
        || !output.is_aligned()
    {
        return -1;
    }
    let values = slice::from_raw_parts(values, rows);
    let mut counts = bounded_counts(values, floating == 1, 32, key_only == 1);
    if counts[1] == 32 {
        let mut last = None;
        counts = [0, 0];
        for &bits in values {
            let Some(key) = numeric_key(bits, floating == 1) else {
                if key_only == 1 {
                    *output = [0, 0];
                    return 0;
                }
                continue;
            };
            if last > Some(key) {
                return 1;
            }
            counts[0] += 1;
            if last != Some(key) {
                counts[1] += 1;
                last = Some(key);
            } else if key_only == 1 {
                *output = [0, 0];
                return 0;
            }
        }
    }
    *output = counts;
    0
}

unsafe fn all_values(values: *const f64, rows: usize, test: impl Fn(f64) -> bool) -> i32 {
    if values.is_null() || !values.is_aligned() || rows > isize::MAX as usize / 8 {
        return -1;
    }
    slice::from_raw_parts(values, rows)
        .iter()
        .copied()
        .all(test) as i32
}

/// # Safety
/// Values must address rows readable, aligned doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_all_zero_one(values: *const f64, rows: usize) -> i32 {
    all_values(values, rows, |v| v == 0.0 || v == 1.0)
}

/// # Safety
/// Values must address rows readable, aligned doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_all_finite(values: *const f64, rows: usize) -> i32 {
    all_values(values, rows, f64::is_finite)
}

/// # Safety
/// Input and outputs are disjoint, aligned buffers of rows elements each.
/// Counts must hold two aligned usizes for true and missing totals.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_threshold(
    values: *const f64,
    rows: usize,
    threshold: f64,
    at_least: u8,
    flags: *mut u8,
    missing: *mut u8,
    counts: *mut usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || at_least > 1
        || flags.is_null()
        || missing.is_null()
        || counts.is_null()
        || !counts.is_aligned()
    {
        return -1;
    }
    let flags = slice::from_raw_parts_mut(flags, rows);
    let missing = slice::from_raw_parts_mut(missing, rows);
    let mut totals = [0usize; 2];
    for (i, &value) in slice::from_raw_parts(values, rows).iter().enumerate() {
        let matches = if at_least == 1 {
            value >= threshold
        } else {
            value <= threshold
        };
        flags[i] = matches as u8;
        missing[i] = value.is_nan() as u8;
        totals[0] += matches as usize;
        totals[1] += missing[i] as usize;
    }
    slice::from_raw_parts_mut(counts, 2).copy_from_slice(&totals);
    0
}

/// # Safety
/// Values must address rows readable, aligned doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_all_counts(values: *const f64, rows: usize) -> i32 {
    all_values(values, rows, |v| {
        v.is_finite() && v >= 0.0 && v.trunc() == v
    })
}

/// # Safety
/// Values must address rows readable, aligned doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_missing_count(values: *const f64, rows: usize) -> i64 {
    if values.is_null() || !values.is_aligned() || rows > isize::MAX as usize / 8 {
        return -1;
    }
    slice::from_raw_parts(values, rows)
        .iter()
        .filter(|v| v.is_nan())
        .count() as i64
}

/// First retained integer that cannot survive a conversion to binary64, or rows.
/// # Safety
/// Values covers rows aligned 64-bit elements and missing covers rows bytes.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_first_inexact(
    values: *const u64,
    missing: *const u8,
    rows: usize,
    signed: u8,
) -> i64 {
    if values.is_null()
        || !values.is_aligned()
        || missing.is_null()
        || rows > isize::MAX as usize / 8
        || signed > 1
    {
        return -1;
    }
    let missing = slice::from_raw_parts(missing, rows);
    for (row, &bits) in slice::from_raw_parts(values, rows).iter().enumerate() {
        let magnitude = if signed == 1 {
            (bits as i64).unsigned_abs()
        } else {
            bits
        };
        if magnitude > 1 << 53
            && missing[row] == 0
            && magnitude.leading_zeros() + magnitude.trailing_zeros() < 11
        {
            return row as i64;
        }
    }
    rows as i64
}

fn discrete_codes(
    values: &[u64],
    bounds: &[[u64; 2]],
    floating: bool,
    missing: u8,
    codes: &mut [u8],
) -> i64 {
    let mut lookup = std::collections::HashMap::with_capacity(bounds.len());
    for (i, &[point, _]) in bounds.iter().enumerate() {
        if let Some(key) = numeric_key(point, floating) {
            lookup.entry(key).or_insert((i + 1) as u8);
        }
    }
    let mut uncovered = 0;
    for (&value, code) in values.iter().zip(codes) {
        *code = match numeric_key(value, floating) {
            None => missing,
            Some(key) => match lookup.get(&key) {
                Some(&label) => label,
                None => {
                    uncovered += 1;
                    0
                }
            },
        };
    }
    uncovered
}

fn interval_codes<T: PartialOrd + Copy>(
    values: &[T],
    bounds: &[[T; 2]],
    missing: u8,
    is_missing: impl Fn(T) -> bool,
    codes: &mut [u8],
) -> i64 {
    let mut uncovered = 0;
    for (&value, code) in values.iter().zip(codes) {
        if is_missing(value) {
            *code = missing;
        } else if let Some(i) = bounds
            .iter()
            .position(|&[lo, hi]| lo <= value && value <= hi)
        {
            *code = (i + 1) as u8;
        } else {
            *code = 0;
            uncovered += 1;
        }
    }
    uncovered
}

/// Return the uncovered nonmissing count. Codes are one-based, first match wins.
/// # Safety
/// Values and bounds cover rows and count aligned 64-bit values and pairs respectively.
/// The disjoint output holds rows bytes.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_interval_codes(
    values: *const u64,
    rows: usize,
    bounds: *const [u64; 2],
    count: usize,
    floating: u8,
    missing: u8,
    output: *mut u8,
) -> i64 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || bounds.is_null()
        || !bounds.is_aligned()
        || count > u8::MAX as usize
        || missing as usize > count
        || floating > 1
        || output.is_null()
    {
        return -1;
    }
    let codes = slice::from_raw_parts_mut(output, rows);
    let pairs = slice::from_raw_parts(bounds, count);
    if count > 1 && pairs.iter().all(|[low, high]| low == high) {
        return discrete_codes(
            slice::from_raw_parts(values, rows),
            pairs,
            floating == 1,
            missing,
            codes,
        );
    }
    if floating == 1 {
        interval_codes(
            slice::from_raw_parts(values.cast::<f64>(), rows),
            slice::from_raw_parts(bounds.cast::<[f64; 2]>(), count),
            missing,
            f64::is_nan,
            codes,
        )
    } else {
        interval_codes(
            slice::from_raw_parts(values.cast::<i64>(), rows),
            slice::from_raw_parts(bounds.cast::<[i64; 2]>(), count),
            missing,
            |_| false,
            codes,
        )
    }
}

/// # Safety
/// Flags cover rows bytes. Prefix is a disjoint aligned buffer of capacity i64 positions.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_mask_summary(
    flags: *const u8,
    rows: usize,
    prefix: *mut i64,
    capacity: usize,
) -> i64 {
    if flags.is_null()
        || rows > isize::MAX as usize
        || prefix.is_null()
        || !prefix.is_aligned()
        || capacity > isize::MAX as usize / 8
    {
        return -1;
    }
    let prefix = slice::from_raw_parts_mut(prefix, capacity);
    let mut count = 0;
    for (position, &flag) in slice::from_raw_parts(flags, rows).iter().enumerate() {
        if flag != 0 {
            if count < capacity {
                prefix[count] = position as i64;
            }
            count += 1;
        }
    }
    count as i64
}

fn numeric_key(bits: u64, floating: bool) -> Option<u64> {
    if !floating {
        return Some(bits);
    }
    let value = f64::from_bits(bits);
    (!value.is_nan()).then_some(if value == 0.0 { 0 } else { bits })
}

/// # Safety
/// Values and targets address rows and size aligned 64-bit elements respectively.
/// Mask covers rows. If non-null, present covers size. Outputs must be disjoint.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_membership(
    values: *const u64,
    rows: usize,
    targets: *const u64,
    size: usize,
    floating: u8,
    exclude: u8,
    mask: *mut u8,
    present: *mut u8,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || targets.is_null()
        || !targets.is_aligned()
        || rows.max(size) > isize::MAX as usize / 8
        || mask.is_null()
        || floating > 1
        || exclude > 1
    {
        return -1;
    }
    let floating = floating == 1;
    let targets = slice::from_raw_parts(targets, size);
    let values = slice::from_raw_parts(values, rows);
    let mask = slice::from_raw_parts_mut(mask, rows);
    let present = (!present.is_null()).then(|| slice::from_raw_parts_mut(present, size));
    if let [target] = targets {
        let Some(target) = numeric_key(*target, floating) else {
            return -1;
        };
        let mut found = 0;
        for (&value, flag) in values.iter().zip(mask) {
            *flag = match numeric_key(value, floating) {
                None => 0,
                Some(key) => {
                    let equal = u8::from(key == target);
                    found |= equal;
                    equal ^ exclude
                }
            };
        }
        if let Some(present) = present {
            present[0] = found;
        }
        return 0;
    }
    let mut found = std::collections::HashMap::new();
    for &target in targets {
        let Some(key) = numeric_key(target, floating) else {
            return -1;
        };
        found.insert(key, false);
    }
    for (&value, flag) in values.iter().zip(mask) {
        *flag = match numeric_key(value, floating) {
            None => 0,
            Some(key) => match found.get_mut(&key) {
                Some(hit) => {
                    *hit = true;
                    1 - exclude
                }
                None => exclude,
            },
        };
    }
    if let Some(present) = present {
        for (&target, seen) in targets.iter().zip(present) {
            *seen = numeric_key(target, floating).is_some_and(|key| found[&key]) as u8;
        }
    }
    0
}

/// # Safety
/// Values addresses rows aligned 64-bit elements. Levels addresses groups such elements,
/// or is null to discover at most groups nonmissing levels in first appearance order.
/// Disjoint outputs have capacity for rows positions and groups + 2 offsets.
/// Discovery writes only displayed positions. The final offset is the input length.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_positions(
    values: *const u64,
    rows: usize,
    levels: *const u64,
    groups: usize,
    floating: u8,
    positions: *mut usize,
    offsets: *mut usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || (!levels.is_null() && !levels.is_aligned())
        || rows > isize::MAX as usize / 8
        || groups > u8::MAX as usize
        || floating > 1
        || positions.is_null()
        || !positions.is_aligned()
        || offsets.is_null()
        || !offsets.is_aligned()
    {
        return -1;
    }
    let mut index = std::collections::HashMap::with_capacity(groups);
    let discover = levels.is_null();
    let declared = if discover {
        &[][..]
    } else {
        slice::from_raw_parts(levels, groups)
    };
    for (rank, &bits) in declared.iter().enumerate() {
        let Some(key) = numeric_key(bits, floating == 1) else {
            return -1;
        };
        if index.insert(key, rank as u8).is_some() {
            return -1;
        }
    }
    let offsets = slice::from_raw_parts_mut(offsets, groups + 2);
    offsets.fill(0);
    let mut codes = Vec::with_capacity(rows);
    for &bits in slice::from_raw_parts(values, rows) {
        let rank = match numeric_key(bits, floating == 1) {
            None => groups as u8,
            Some(key) => match index.get(&key) {
                Some(&rank) => rank,
                None if discover => {
                    let next = index.len();
                    if next < groups {
                        index.insert(key, next as u8);
                    }
                    next as u8
                }
                None => return -1,
            },
        };
        codes.push(rank);
        offsets[rank as usize + 1] += 1;
    }
    let displayed = if discover {
        offsets[groups + 1] = rows;
        &mut offsets[..groups + 1]
    } else {
        offsets
    };
    scatter_codes(&codes, slice::from_raw_parts_mut(positions, rows), displayed);
    0
}

fn scatter_codes<T: Copy + Into<usize>>(
    codes: &[T],
    positions: &mut [usize],
    offsets: &mut [usize],
) {
    for i in 1..offsets.len() {
        offsets[i] += offsets[i - 1];
    }
    let mut next = offsets[..offsets.len() - 1].to_vec();
    for (position, &rank) in codes.iter().enumerate() {
        if let Some(slot) = next.get_mut(rank.into()) {
            positions[*slot] = position;
            *slot += 1;
        }
    }
}

/// # Safety
/// Codes and positions address rows aligned usize entries. Offsets holds groups + 1.
/// Outputs must be disjoint from one another and from the input.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_group_codes(
    codes: *const usize,
    rows: usize,
    groups: usize,
    positions: *mut usize,
    offsets: *mut usize,
) -> i32 {
    if codes.is_null()
        || !codes.is_aligned()
        || positions.is_null()
        || !positions.is_aligned()
        || offsets.is_null()
        || !offsets.is_aligned()
        || groups > rows
        || rows >= isize::MAX as usize / std::mem::size_of::<usize>()
    {
        return -1;
    }
    let codes = slice::from_raw_parts(codes, rows);
    let offsets = slice::from_raw_parts_mut(offsets, groups + 1);
    offsets.fill(0);
    for &code in codes {
        if code >= groups {
            return -1;
        }
        offsets[code + 1] += 1;
    }
    scatter_codes(codes, slice::from_raw_parts_mut(positions, rows), offsets);
    0
}

fn select_page<T: PartialOrd>(values: &[T], offset: usize, descending: bool, output: &mut [usize]) {
    let compare = |&left: &usize, &right: &usize| {
        let (a, b) = (&values[left], &values[right]);
        match a.partial_cmp(b) {
            Some(order) if descending => order.reverse(),
            Some(order) => order,
            None => (a.partial_cmp(a).is_none()).cmp(&b.partial_cmp(b).is_none()),
        }
        .then(left.cmp(&right))
    };
    let mut order: Vec<usize> = (0..values.len()).collect();
    if offset > 0 {
        order.select_nth_unstable_by(offset, compare);
    }
    let tail = &mut order[offset..];
    if output.len() < tail.len() {
        tail.select_nth_unstable_by(output.len(), compare);
    }
    output.copy_from_slice(&tail[..output.len()]);
    output.sort_unstable_by(compare);
}

/// # Safety
/// Values addresses rows aligned 64-bit numbers. Output addresses count
/// aligned positions, disjoint from the input.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_ordered_page(
    values: *const u64,
    rows: usize,
    kind: u8,
    descending: u8,
    offset: usize,
    count: usize,
    output: *mut usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || descending > 1
        || count == 0
        || offset >= rows
        || count > rows - offset
        || output.is_null()
        || !output.is_aligned()
    {
        return -1;
    }
    let output = slice::from_raw_parts_mut(output, count);
    match kind {
        b'f' => select_page(
            slice::from_raw_parts(values.cast::<f64>(), rows),
            offset,
            descending == 1,
            output,
        ),
        b'i' => select_page(
            slice::from_raw_parts(values.cast::<i64>(), rows),
            offset,
            descending == 1,
            output,
        ),
        b'u' => select_page(
            slice::from_raw_parts(values, rows),
            offset,
            descending == 1,
            output,
        ),
        _ => return -1,
    }
    0
}

/// # Safety
/// Values addresses rows aligned 64-bit numbers, sorted with missing values last.
/// Output addresses capacity disjoint aligned triples (first row, last run start, stop).
#[no_mangle]
pub unsafe extern "C" fn arboris_data_sorted_run_bins(
    values: *const u64,
    rows: usize,
    floating: u8,
    output: *mut [usize; 3],
    capacity: usize,
) -> i64 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || floating > 1
        || output.is_null()
        || !output.is_aligned()
        || capacity > isize::MAX as usize / std::mem::size_of::<[usize; 3]>()
    {
        return -1;
    }
    let values = slice::from_raw_parts(values, rows);
    let key = |&bits: &u64| numeric_key(bits, floating == 1);
    let end = values.partition_point(|bits| key(bits).is_some());
    let runs = || values[..end].chunk_by(|a, b| key(a) == key(b));
    let distinct = runs().count();
    let bins = capacity.min(distinct);
    let mut runs = runs();
    let mut row = 0;
    for (i, bounds) in slice::from_raw_parts_mut(output, bins)
        .iter_mut()
        .enumerate()
    {
        let start = row;
        let mut last = row;
        let width = distinct / bins + usize::from(i < distinct % bins);
        for run in runs.by_ref().take(width) {
            last = row;
            row += run.len();
        }
        *bounds = [start, last, row];
    }
    distinct as i64
}

/// # Safety
/// Values addresses rows aligned 64-bit numbers. Output addresses four disjoint
/// usize slots for observed count, positive, integer, and both binary levels.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_numeric_traits(
    values: *const u64,
    rows: usize,
    kind: u8,
    output: *mut usize,
) -> i32 {
    if values.is_null()
        || !values.is_aligned()
        || rows > isize::MAX as usize / 8
        || !matches!(kind, b'f' | b'i' | b'u')
        || output.is_null()
        || !output.is_aligned()
    {
        return -1;
    }
    let mut observed = 0;
    let mut positive = true;
    let mut integral = true;
    let mut levels = 0u8;
    for &bits in slice::from_raw_parts(values, rows) {
        let Some(key) = numeric_key(bits, kind == b'f') else {
            continue;
        };
        observed += 1;
        let one = match kind {
            b'f' => {
                let value = f64::from_bits(key);
                if value.is_infinite() {
                    return 1;
                }
                positive &= value > 0.0;
                integral &= value.trunc() == value;
                value == 1.0
            }
            _ => {
                positive &= if kind == b'i' {
                    (key as i64) > 0
                } else {
                    key > 0
                };
                key == 1
            }
        };
        levels |= if key == 0 {
            1
        } else if one {
            2
        } else {
            4
        };
    }
    slice::from_raw_parts_mut(output, 4).copy_from_slice(&[
        observed,
        usize::from(positive),
        usize::from(integral),
        usize::from(levels == 3),
    ]);
    0
}

/// # Safety
/// Columns addresses width aligned pointers to rows aligned f64 elements each.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_complete_count(
    columns: *const *const f64,
    width: usize,
    rows: usize,
) -> i64 {
    arboris_data_complete_rows(columns, width, rows, std::ptr::null_mut())
}

/// # Safety
/// Columns addresses width aligned pointers to rows aligned f64 elements each.
/// If non-null, output addresses rows writable bytes disjoint from the inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_complete_rows(
    columns: *const *const f64,
    width: usize,
    rows: usize,
    output: *mut u8,
) -> i64 {
    if columns.is_null()
        || !columns.is_aligned()
        || width > isize::MAX as usize / std::mem::size_of::<&[f64]>()
        || rows > isize::MAX as usize / 8
    {
        return -1;
    }
    let mut inputs = Vec::with_capacity(width);
    for &values in slice::from_raw_parts(columns, width) {
        if values.is_null() || !values.is_aligned() {
            return -1;
        }
        inputs.push(slice::from_raw_parts(values, rows));
    }
    observation_mask(rows, output, |row| {
        inputs.iter().all(|column| !column[row].is_nan())
    })
}

fn valid_numeric_stride(len: usize, stride: isize) -> bool {
    len <= isize::MAX as usize / 8
        && stride % 8 == 0
        && stride.unsigned_abs() <= isize::MAX as usize / len.saturating_sub(1).max(1)
}

/// # Safety
/// Columns and byte strides each address width entries. Every indexed element
/// must refer to a live aligned f64 in the allocation holding its column.
/// A non-null output addresses rows writable bytes disjoint from the inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_complete_strided(
    columns: *const *const f64,
    strides: *const isize,
    width: usize,
    rows: usize,
    output: *mut u8,
) -> i64 {
    if columns.is_null()
        || !columns.is_aligned()
        || strides.is_null()
        || !strides.is_aligned()
        || width > isize::MAX as usize / std::mem::size_of::<isize>()
        || rows > isize::MAX as usize / 8
    {
        return -1;
    }
    let columns = slice::from_raw_parts(columns, width);
    let strides = slice::from_raw_parts(strides, width);
    let inputs = columns.iter().zip(strides);
    if inputs.clone().any(|(&column, &stride)| {
        column.is_null() || !column.is_aligned() || !valid_numeric_stride(rows, stride)
    }) {
        return -1;
    }
    observation_mask(rows, output, |row| {
        inputs
            .clone()
            .all(|(&column, &stride)| !(*column.byte_offset(row as isize * stride)).is_nan())
    })
}

/// Accumulate a column into a row-wise union or into one bit of a joint pattern.
/// # Safety
/// Each source step addresses a live aligned double. Output steps address
/// writable bytes disjoint from the source. Strides are in bytes.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_mark_missing(
    values: *const f64,
    rows: usize,
    stride: isize,
    output: *mut u8,
    width: usize,
    flag: u8,
) -> i64 {
    if values.is_null()
        || !values.is_aligned()
        || output.is_null()
        || width == 0
        || !flag.is_power_of_two()
        || !valid_numeric_stride(rows, stride)
        || width > isize::MAX as usize / rows.saturating_sub(1).max(1)
    {
        return -1;
    }
    let mut missing = 0;
    for row in 0..rows {
        if (*values.byte_offset(row as isize * stride)).is_nan() {
            *output.add(row * width) |= flag;
            missing += 1;
        }
    }
    missing
}

unsafe fn observation_mask(rows: usize, output: *mut u8, observed: impl Fn(usize) -> bool) -> i64 {
    if output.is_null() {
        return (0..rows).filter(|&row| observed(row)).count() as i64;
    }
    let mut count = 0;
    for (row, slot) in slice::from_raw_parts_mut(output, rows)
        .iter_mut()
        .enumerate()
    {
        *slot = observed(row) as u8;
        count += i64::from(*slot);
    }
    count
}

/// # Safety
/// The strided source and destination address rows and count live elements.
/// A non-null selection addresses count indices. Output is disjoint from both.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_gather_numeric(
    source: *const u64,
    rows: usize,
    stride: isize,
    kind: u8,
    positions: *const usize,
    count: usize,
    target: *mut f64,
    step: isize,
    finite: u8,
    integer_limit: u64,
) -> i32 {
    if source.is_null()
        || !source.is_aligned()
        || !valid_numeric_stride(rows, stride)
        || target.is_null()
        || !target.is_aligned()
        || !valid_numeric_stride(count, step)
        || !positions.is_aligned()
        || (positions.is_null() && count != rows)
        || !matches!(kind, b'i' | b'u' | b'f')
    {
        return -1;
    }
    for i in 0..count {
        let row = if positions.is_null() {
            i
        } else {
            *positions.add(i)
        };
        if row >= rows {
            return -1;
        }
        let bits = *source.byte_offset(row as isize * stride);
        let value = match kind {
            b'f' => {
                let value = f64::from_bits(bits);
                if finite != 0 && !value.is_finite() {
                    return 1;
                }
                value
            }
            b'i' => {
                let value = bits as i64;
                if value.unsigned_abs() > integer_limit {
                    return 2;
                }
                value as f64
            }
            _ => {
                if bits > integer_limit {
                    return 2;
                }
                bits as f64
            }
        };
        *target.byte_offset(i as isize * step) = value;
    }
    0
}

/// # Safety
/// Values address rows aligned int64 or float64 coordinates.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_regular_grid(
    values: *const u64,
    rows: usize,
    floating: u8,
    step: f64,
    tolerance: f64,
) -> i32 {
    if values.is_null() || !values.is_aligned() || rows < 2 || rows > isize::MAX as usize / 8 {
        return -1;
    }
    if floating == 0 {
        let values = slice::from_raw_parts(values.cast::<i64>(), rows);
        let delta = |pair: &[i64]| i128::from(pair[1]) - i128::from(pair[0]);
        let first = delta(values);
        return i32::from(values.windows(2).all(|pair| delta(pair) == first));
    }
    let values = slice::from_raw_parts(values.cast::<f64>(), rows);
    let mut regular = true;
    for (index, pair) in values.windows(2).enumerate() {
        let delta = pair[1] - pair[0];
        if delta <= 0.0 || !delta.is_finite() {
            return 2;
        }
        let expected = values[0] + step * (index + 1) as f64;
        regular &= (pair[1] - expected).abs() <= tolerance;
    }
    i32::from(regular)
}
