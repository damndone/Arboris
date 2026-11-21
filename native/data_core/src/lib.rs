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
