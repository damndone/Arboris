use crate::numeric_key;
use std::collections::HashSet;
use std::hash::{Hash, Hasher};
use std::slice;

struct Column<'a> {
    values: &'a [u64],
    floating: bool,
}

impl Column<'_> {
    fn key(&self, index: usize) -> u64 {
        numeric_key(self.values[index], self.floating).unwrap_or(f64::NAN.to_bits())
    }
}

struct Table<'a>(Vec<Column<'a>>);

struct Row<'a> {
    table: &'a Table<'a>,
    index: usize,
}

impl Hash for Row<'_> {
    fn hash<H: Hasher>(&self, state: &mut H) {
        for column in &self.table.0 {
            column.key(self.index).hash(state);
        }
    }
}

impl PartialEq for Row<'_> {
    fn eq(&self, other: &Self) -> bool {
        std::ptr::eq(self.table, other.table)
            && self
                .table
                .0
                .iter()
                .all(|col| col.key(self.index) == col.key(other.index))
    }
}

impl Eq for Row<'_> {}

/// # Safety
/// Columns and floating address width pointers and flags respectively.
/// Each borrowed column must contain rows aligned 64-bit numbers.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_duplicate_count(
    columns: *const *const u64,
    floating: *const u8,
    width: usize,
    rows: usize,
    stop_at_first: u8,
) -> i64 {
    if columns.is_null()
        || !columns.is_aligned()
        || floating.is_null()
        || width == 0
        || width > isize::MAX as usize / std::mem::size_of::<Column>()
        || rows > isize::MAX as usize / 8
        || stop_at_first > 1
    {
        return -1;
    }
    let mut table = Table(Vec::with_capacity(width));
    for (&values, &kind) in slice::from_raw_parts(columns, width)
        .iter()
        .zip(slice::from_raw_parts(floating, width))
    {
        if values.is_null() || !values.is_aligned() || kind > 1 {
            return -1;
        }
        table.0.push(Column {
            values: slice::from_raw_parts(values, rows),
            floating: kind == 1,
        });
    }
    let mut representatives = HashSet::new();
    let mut count = 0;
    for index in 0..rows {
        if !representatives.insert(Row {
            table: &table,
            index,
        }) {
            count += 1;
            if stop_at_first == 1 {
                break;
            }
        }
    }
    count
}
