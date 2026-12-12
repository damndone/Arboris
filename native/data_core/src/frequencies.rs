use crate::numeric_key;
use std::cmp::Reverse;
use std::collections::{hash_map::Entry, BinaryHeap, HashMap};
use std::slice;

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
