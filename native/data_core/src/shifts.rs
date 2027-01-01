//! Differences between a row and an earlier one, exact for integers.
use crate::table::{borrow_columns, ColumnView};
use std::slice;

/// # Safety
/// Column addresses one numeric descriptor covering rows. Output and missing hold one slot per
/// row, aligned, writable and disjoint from the inputs. A row whose value or earlier value is
/// absent is flagged and holds zero. An integer column gives signed 64-bit integers, a floating
/// one doubles. Returns the number of integer differences that do not fit, or -1.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_differences(
    column: *const ColumnView,
    rows: usize,
    step: usize,
    output: *mut u64,
    missing: *mut u8,
) -> i64 {
    let Some(column) = borrow_columns(column, 1, rows).and_then(|mut columns| columns.pop()) else {
        return -1;
    };
    if column.is_text()
        || step == 0
        || output.is_null()
        || !output.is_aligned()
        || missing.is_null()
    {
        return -1;
    }
    let output = slice::from_raw_parts_mut(output, rows);
    let missing = slice::from_raw_parts_mut(missing, rows);
    let mut overflowed = 0;
    for (row, (slot, absent)) in output.iter_mut().zip(missing).enumerate() {
        let earlier = row.checked_sub(step);
        let pair = earlier.filter(|&earlier| column.present(row) && column.present(earlier));
        *absent = u8::from(pair.is_none());
        *slot = pair.map_or(0, |earlier| {
            if column.is_real() {
                return (column.real(row) - column.real(earlier)).to_bits();
            }
            let difference = column.integer(row) - column.integer(earlier);
            i64::try_from(difference).map_or_else(
                |_| {
                    overflowed += 1;
                    0
                },
                |value| value as u64,
            )
        });
    }
    overflowed
}
