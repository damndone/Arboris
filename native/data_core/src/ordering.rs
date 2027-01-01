//! Stable row order over several typed keys.
use crate::table::{borrow_columns, Column, ColumnView, Key};
use std::cmp::Ordering;
use std::slice;

pub const DESCENDING: u8 = 1;
pub const MISSING_FIRST: u8 = 2;

pub fn compare_keys(left: Key, right: Key, options: u8) -> Ordering {
    match (left == Key::Missing, right == Key::Missing) {
        (false, false) if options & DESCENDING != 0 => right.compare(&left),
        (false, false) => left.compare(&right),
        (a, b) if options & MISSING_FIRST != 0 => b.cmp(&a),
        (a, b) => a.cmp(&b),
    }
}

fn leading_prefix(column: &Column, row: usize, options: u8) -> u64 {
    match column.prefix(row) {
        Some(prefix) if options & DESCENDING != 0 => !prefix,
        Some(prefix) => prefix,
        None if options & MISSING_FIRST != 0 => 0,
        None => u64::MAX,
    }
}

pub fn stable_order(columns: &[Column], options: &[u8], output: &mut [usize]) {
    let mut entries: Vec<(u64, usize)> = (0..output.len())
        .map(|row| (leading_prefix(&columns[0], row, options[0]), row))
        .collect();
    entries.sort_unstable_by(|&(a, left), &(b, right)| {
        a.cmp(&b)
            .then_with(|| {
                columns
                    .iter()
                    .zip(options)
                    .map(|(column, &option)| {
                        compare_keys(column.key(left), column.key(right), option)
                    })
                    .find(|order| order.is_ne())
                    .unwrap_or(Ordering::Equal)
            })
            .then(left.cmp(&right))
    });
    for (slot, (_, row)) in output.iter_mut().zip(entries) {
        *slot = row;
    }
}

/// # Safety
/// Columns and options address width descriptors and option bytes. Every descriptor covers rows.
/// Output addresses rows aligned positions disjoint from the inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_row_order(
    columns: *const ColumnView,
    options: *const u8,
    width: usize,
    rows: usize,
    output: *mut usize,
) -> i32 {
    let Some(columns) = borrow_columns(columns, width, rows) else {
        return -1;
    };
    if options.is_null() || output.is_null() || !output.is_aligned() {
        return -1;
    }
    let options = slice::from_raw_parts(options, width);
    if options
        .iter()
        .any(|option| option & !(DESCENDING | MISSING_FIRST) != 0)
    {
        return -1;
    }
    stable_order(&columns, options, slice::from_raw_parts_mut(output, rows));
    0
}
