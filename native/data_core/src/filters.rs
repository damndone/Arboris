//! Row conditions compared by exact value, whatever the number types on either side.
use crate::row_groups::{hash_row, RowIndex};
use crate::table::{borrow_columns, Column, ColumnView, Key, Values};
use std::slice;

const ANY_OF: u8 = 0;
const NONE_OF: u8 = 1;
const ABOVE: u8 = 2;
const AT_LEAST: u8 = 3;
const BELOW: u8 = 4;
const AT_MOST: u8 = 5;
const MISSING: u8 = 6;
const PRESENT: u8 = 7;

const WHOLE_LINE: (i128, i128) = (i128::MIN, i128::MAX);
const NO_INTEGER: (i128, i128) = (1, 0);
const NO_REAL: (f64, f64) = (1.0, 0.0);

/// The integers that satisfy one comparison, as a closed interval.
fn integers(operator: u8, bound: Key) -> (i128, i128) {
    let (floor, exact) = match bound {
        Key::Integer(value) => (value, true),
        Key::Real(value) if value.is_finite() && value.abs() < 1e30 => {
            (value.floor() as i128, false)
        }
        Key::Real(value) => {
            let holds = if value > 0.0 {
                matches!(operator, BELOW | AT_MOST)
            } else {
                matches!(operator, ABOVE | AT_LEAST)
            };
            return if holds { WHOLE_LINE } else { NO_INTEGER };
        }
        _ => return NO_INTEGER,
    };
    match operator {
        ABOVE => (floor + 1, i128::MAX),
        AT_LEAST => (floor + i128::from(!exact), i128::MAX),
        BELOW => (i128::MIN, floor - i128::from(exact)),
        AT_MOST => (i128::MIN, floor),
        _ if exact => (floor, floor),
        _ => NO_INTEGER,
    }
}

/// The doubles that satisfy one comparison, as a closed interval.
fn reals(operator: u8, bound: Key) -> (f64, f64) {
    let (nearest, side) = match bound {
        Key::Integer(value) => {
            let nearest = value as f64;
            (nearest, (nearest as i128).cmp(&value))
        }
        Key::Real(value) => (value, std::cmp::Ordering::Equal),
        _ => return NO_REAL,
    };
    match operator {
        ABOVE if nearest == f64::INFINITY => NO_REAL,
        ABOVE if side.is_gt() => (nearest, f64::INFINITY),
        ABOVE => (nearest.next_up(), f64::INFINITY),
        AT_LEAST if side.is_lt() => (nearest.next_up(), f64::INFINITY),
        AT_LEAST => (nearest, f64::INFINITY),
        BELOW if nearest == f64::NEG_INFINITY => NO_REAL,
        BELOW if side.is_lt() => (f64::NEG_INFINITY, nearest),
        BELOW => (f64::NEG_INFINITY, nearest.next_down()),
        AT_MOST if side.is_gt() => (f64::NEG_INFINITY, nearest.next_down()),
        AT_MOST => (f64::NEG_INFINITY, nearest),
        _ if side.is_eq() => (nearest, nearest),
        _ => NO_REAL,
    }
}

/// Clears the rows of the mask that fail, and says whether any present row was hit.
fn narrow(column: &Column, mask: &mut [u8], negate: bool, hits: impl Fn(usize) -> bool) -> bool {
    let mut any = false;
    for (row, kept) in mask.iter_mut().enumerate() {
        let present = column.present(row);
        let hit = present & hits(row);
        any |= hit;
        *kept &= u8::from(present & (hit != negate));
    }
    any
}

fn within<T: PartialOrd + Copy>(values: &[T], (low, high): (T, T)) -> impl Fn(usize) -> bool + '_ {
    move |row| low <= values[row] && values[row] <= high
}

fn clamped((low, high): (i128, i128), least: i128, most: i128) -> Option<(i128, i128)> {
    let (low, high) = (low.max(least), high.min(most));
    (low <= high).then_some((low, high))
}

fn against_bound(column: &Column, bound: Key, operator: u8, mask: &mut [u8]) -> bool {
    let negate = operator == NONE_OF;
    match column.values {
        Values::Signed(values) => {
            let range = clamped(integers(operator, bound), i64::MIN.into(), i64::MAX.into());
            let range = range.map_or((1, 0), |(low, high)| (low as i64, high as i64));
            narrow(column, mask, negate, within(values, range))
        }
        Values::Unsigned(values) => {
            let range = clamped(integers(operator, bound), 0, u64::MAX.into());
            let range = range.map_or((1, 0), |(low, high)| (low as u64, high as u64));
            narrow(column, mask, negate, within(values, range))
        }
        Values::Float(values) => {
            narrow(column, mask, negate, within(values, reals(operator, bound)))
        }
        Values::Text(..) => narrow(column, mask, negate, |row| {
            let order = column.key(row).compare(&bound);
            match operator {
                ABOVE => order.is_gt(),
                AT_LEAST => order.is_ge(),
                BELOW => order.is_lt(),
                AT_MOST => order.is_le(),
                _ => order.is_eq(),
            }
        }),
    }
}

fn against_list(
    column: &Column,
    operands: &[Column],
    negate: bool,
    mask: &mut [u8],
    found: &mut [u8],
) {
    let mut index = RowIndex::new();
    let mut original = Vec::with_capacity(operands.len());
    for (entry, operand) in operands.iter().enumerate() {
        let same = |other: usize| operands[other].key(0) == operand.key(0);
        let earlier = index.insert(hash_row(slice::from_ref(operand), 0), entry, same);
        original.push(earlier.unwrap_or(entry));
    }
    let seen = std::cell::RefCell::new(vec![false; operands.len()]);
    narrow(column, mask, negate, |row| {
        let key = column.key(row);
        let hash = hash_row(slice::from_ref(column), row);
        let entry = index.find(hash, |entry| operands[entry].key(0) == key);
        entry.is_some_and(|entry| {
            seen.borrow_mut()[entry] = true;
            true
        })
    });
    let seen = seen.into_inner();
    for (flag, entry) in found.iter_mut().zip(original) {
        *flag = u8::from(seen[entry]);
    }
}

/// # Safety
/// Column addresses one descriptor covering rows. Operands addresses count descriptors of one
/// row each, of the column's own family, text or numbers. Mask holds one flag per row and found
/// one per operand, both writable and disjoint from the inputs. Rows that fail are cleared.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_narrow_rows(
    column: *const ColumnView,
    rows: usize,
    operator: u8,
    operands: *const ColumnView,
    count: usize,
    mask: *mut u8,
    found: *mut u8,
) -> i32 {
    let Some(column) = borrow_columns(column, 1, rows).and_then(|mut columns| columns.pop()) else {
        return -1;
    };
    if mask.is_null() {
        return -1;
    }
    let mask = slice::from_raw_parts_mut(mask, rows);
    if matches!(operator, MISSING | PRESENT) {
        for (row, kept) in mask.iter_mut().enumerate() {
            *kept &= u8::from(column.present(row) == (operator == PRESENT));
        }
        return 0;
    }
    let Some(operands) = borrow_columns(operands, count, 1) else {
        return -1;
    };
    let comparable = |operand: &Column| operand.present(0) && operand.is_text() == column.is_text();
    if operator > PRESENT || found.is_null() || !operands.iter().all(comparable) {
        return -1;
    }
    let found = slice::from_raw_parts_mut(found, count);
    match (operands.as_slice(), operator) {
        ([only], _) => {
            found[0] = u8::from(against_bound(&column, only.key(0), operator, mask));
        }
        (list, ANY_OF | NONE_OF) => {
            against_list(&column, list, operator == NONE_OF, mask, found);
        }
        _ => return -1,
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cmp::Ordering;

    fn holds(operator: u8, order: Ordering) -> bool {
        match operator {
            ABOVE => order.is_gt(),
            AT_LEAST => order.is_ge(),
            BELOW => order.is_lt(),
            AT_MOST => order.is_le(),
            _ => order.is_eq(),
        }
    }

    #[test]
    fn intervals_agree_with_the_exact_order() {
        let edge = 1i64 << 53;
        let whole = [
            i64::MIN,
            -edge - 1,
            -edge,
            -3,
            -2,
            0,
            1,
            2,
            3,
            edge,
            edge + 1,
            edge + 2,
            i64::MAX,
        ];
        let real = [
            f64::NEG_INFINITY,
            -1e300,
            -1e20,
            -(2f64.powi(63)),
            -2.5,
            -0.0,
            5e-324,
            2.0,
            2.5,
            2f64.powi(53),
            2f64.powi(53) + 2.0,
            2f64.powi(63),
            2f64.powi(64),
            1e31,
            f64::INFINITY,
        ];
        let columns = [
            Column {
                values: Values::Signed(&whole),
                missing: None,
            },
            Column {
                values: Values::Float(&real),
                missing: None,
            },
        ];
        fn keys<'a>(column: &Column<'a>, whole: usize, real: usize) -> Vec<Key<'a>> {
            let rows = if column.is_real() { real } else { whole };
            (0..rows).map(|row| column.key(row)).collect()
        }
        for bounds in &columns {
            for column in &columns {
                let expected = keys(column, whole.len(), real.len());
                for bound in keys(bounds, whole.len(), real.len()) {
                    for operator in [ANY_OF, ABOVE, AT_LEAST, BELOW, AT_MOST] {
                        let mut mask = vec![1; expected.len()];
                        against_bound(column, bound, operator, &mut mask);
                        for (kept, key) in mask.iter().zip(&expected) {
                            assert_eq!(*kept == 1, holds(operator, key.compare(&bound)));
                        }
                    }
                }
            }
        }
    }
}
