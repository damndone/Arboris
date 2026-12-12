//! Registered-column validity bitmaps, little-endian within each byte.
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
    if values.is_null() || !values.is_aligned() || rows > isize::MAX as usize / 8 || floating > 1 {
        return -1;
    }
    let mut seen = [0; 2];
    let mut count = 0;
    for mut key in slice::from_raw_parts(values, rows).iter().copied() {
        if floating == 1 {
            let value = f64::from_bits(key);
            if value.is_nan() {
                continue;
            }
            if value == 0.0 {
                key = 0;
            }
        }
        if !seen[..count].contains(&key) {
            if count == seen.len() {
                return 3;
            }
            seen[count] = key;
            count += 1;
        }
    }
    count as i32
}
