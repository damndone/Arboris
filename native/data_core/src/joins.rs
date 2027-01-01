//! Row pairs of two tables whose second table holds each key once.
use crate::ordering::compare_keys;
use crate::row_groups::{equal_rows, hash_row, RowIndex};
use crate::table::{borrow_columns, Column, ColumnView, Key};
use std::cmp::Ordering;
use std::slice;

const INNER: u8 = 0;
const LEFT: u8 = 1;
const RIGHT: u8 = 2;
const OUTER: u8 = 3;
const ABSENT: usize = usize::MAX;

type Pair = (usize, usize);

/// The right row of every left row, or the number of right rows that repeat a key.
fn partners(left: &[Column], right: &[Column], rows: [usize; 2]) -> Result<Vec<usize>, usize> {
    let mut index = RowIndex::new();
    let mut repeats = 0;
    for row in 0..rows[1] {
        let same = |other| equal_rows(right, other, right, row);
        repeats += usize::from(index.insert(hash_row(right, row), row, same).is_some());
    }
    if repeats > 0 {
        return Err(repeats);
    }
    Ok((0..rows[0])
        .map(|row| {
            let same = |other| equal_rows(left, row, right, other);
            index.find(hash_row(left, row), same).unwrap_or(ABSENT)
        })
        .collect())
}

fn in_right_order(partner: &[usize], right_rows: usize) -> Vec<Pair> {
    let mut starts = vec![0; right_rows + 1];
    for &right in partner.iter().filter(|&&right| right != ABSENT) {
        starts[right + 1] += 1;
    }
    let mut pairs = Vec::with_capacity(partner.len() + right_rows);
    let mut next = Vec::with_capacity(right_rows);
    for right in 0..right_rows {
        next.push(pairs.len());
        pairs.resize(pairs.len() + starts[right + 1].max(1), (ABSENT, right));
    }
    for (left, &right) in partner.iter().enumerate() {
        if right != ABSENT {
            pairs[next[right]].0 = left;
            next[right] += 1;
        }
    }
    pairs
}

fn in_key_order(
    left: &[Column],
    right: &[Column],
    options: &[u8],
    partner: &[usize],
    rows: usize,
) -> Vec<Pair> {
    let mut matched = vec![false; rows];
    let mut pairs: Vec<Pair> = partner.iter().copied().enumerate().collect();
    for &row in partner.iter().filter(|&&row| row != ABSENT) {
        matched[row] = true;
    }
    pairs.extend(
        (0..rows)
            .filter(|&row| !matched[row])
            .map(|row| (ABSENT, row)),
    );
    pairs.sort_by(|&a, &b| {
        let key = |pair: Pair, column: usize| -> Key {
            if pair.0 == ABSENT {
                right[column].key(pair.1)
            } else {
                left[column].key(pair.0)
            }
        };
        (0..left.len())
            .map(|column| compare_keys(key(a, column), key(b, column), options[column]))
            .find(|order| order.is_ne())
            .unwrap_or(Ordering::Equal)
    });
    pairs
}

/// # Safety
/// Left and right address width descriptors covering left_rows and right_rows. Options holds one
/// row order byte for each key, read by an outer merge. Both outputs
/// address left_rows + right_rows aligned positions and summary two sizes, all disjoint.
/// Summary receives the pair count and the number of right rows that repeat a key. With repeats,
/// no pair is written. An absent side is -1.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_match_rows(
    left: *const ColumnView,
    right: *const ColumnView,
    options: *const u8,
    width: usize,
    left_rows: usize,
    right_rows: usize,
    how: u8,
    left_output: *mut isize,
    right_output: *mut isize,
    summary: *mut [usize; 2],
) -> i32 {
    let (Some(left), Some(right)) = (
        borrow_columns(left, width, left_rows),
        borrow_columns(right, width, right_rows),
    ) else {
        return -1;
    };
    if left_output.is_null()
        || !left_output.is_aligned()
        || right_output.is_null()
        || !right_output.is_aligned()
        || summary.is_null()
        || !summary.is_aligned()
        || how > OUTER
        || options.is_null()
    {
        return -1;
    }
    let options = slice::from_raw_parts(options, width);
    let partner = match partners(&left, &right, [left_rows, right_rows]) {
        Ok(partner) => partner,
        Err(repeats) => {
            *summary = [0, repeats];
            return 0;
        }
    };
    let pairs = match how {
        INNER | LEFT => partner
            .into_iter()
            .enumerate()
            .filter(|&(_, right)| how == LEFT || right != ABSENT)
            .collect(),
        RIGHT => in_right_order(&partner, right_rows),
        _ => in_key_order(&left, &right, options, &partner, right_rows),
    };
    let left_output = slice::from_raw_parts_mut(left_output, left_rows + right_rows);
    let right_output = slice::from_raw_parts_mut(right_output, left_rows + right_rows);
    for (slot, &(a, b)) in pairs.iter().enumerate() {
        left_output[slot] = a as isize;
        right_output[slot] = b as isize;
    }
    *summary = [pairs.len(), 0];
    0
}
