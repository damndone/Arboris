//! Typed columns borrowed from one table, compared and hashed as row keys.
use std::cmp::Ordering;
use std::slice;

const UNSIGNED_END: f64 = 18_446_744_073_709_551_616.0;

/// One borrowed column. Kind is `i`, `u` or `f` for 64-bit numbers and `t` for UTF-8 text.
/// Text has rows + 1 offsets into length bytes. Missing holds one flag per row, or is null.
#[repr(C)]
pub struct ColumnView {
    kind: usize,
    values: *const u8,
    offsets: *const i64,
    length: usize,
    missing: *const u8,
}

#[derive(Clone, Copy)]
pub enum Values<'a> {
    Signed(&'a [i64]),
    Unsigned(&'a [u64]),
    Float(&'a [f64]),
    Text(&'a [u8], &'a [i64]),
}

pub struct Column<'a> {
    pub values: Values<'a>,
    pub missing: Option<&'a [u8]>,
}

/// A value whose equality is exact across integer and floating columns.
#[derive(Clone, Copy, PartialEq)]
pub enum Key<'a> {
    Missing,
    Integer(i128),
    Real(f64),
    Text(&'a [u8]),
}

impl Key<'_> {
    pub fn compare(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Key::Integer(a), Key::Integer(b)) => a.cmp(b),
            (Key::Real(a), Key::Real(b)) => a.total_cmp(b),
            (Key::Integer(a), Key::Real(b)) => integer_against_real(*a, *b),
            (Key::Real(a), Key::Integer(b)) => integer_against_real(*b, *a).reverse(),
            (Key::Text(a), Key::Text(b)) => a.cmp(b),
            _ => self.rank().cmp(&other.rank()),
        }
    }

    fn rank(&self) -> u8 {
        match self {
            Key::Integer(_) | Key::Real(_) => 0,
            Key::Text(_) => 1,
            Key::Missing => 2,
        }
    }
}

fn integer_against_real(integer: i128, real: f64) -> Ordering {
    if real.abs() >= UNSIGNED_END {
        return 0.0f64.total_cmp(&real);
    }
    if integer <= real.floor() as i128 {
        Ordering::Less
    } else {
        Ordering::Greater
    }
}

fn real_key<'a>(value: f64) -> Key<'a> {
    if value.is_nan() {
        Key::Missing
    } else if value.abs() < UNSIGNED_END && value.trunc() == value {
        Key::Integer(value as i128)
    } else {
        Key::Real(value)
    }
}

impl<'a> Column<'a> {
    pub fn key(&self, row: usize) -> Key<'a> {
        if self.missing.is_some_and(|flags| flags[row] != 0) {
            return Key::Missing;
        }
        match self.values {
            Values::Signed(values) => Key::Integer(values[row].into()),
            Values::Unsigned(values) => Key::Integer(values[row].into()),
            Values::Float(values) => real_key(values[row]),
            Values::Text(bytes, offsets) => {
                Key::Text(&bytes[offsets[row] as usize..offsets[row + 1] as usize])
            }
        }
    }

    pub fn present(&self, row: usize) -> bool {
        self.missing.is_none_or(|flags| flags[row] == 0)
            && !matches!(self.values, Values::Float(values) if values[row].is_nan())
    }

    pub fn is_text(&self) -> bool {
        matches!(self.values, Values::Text(..))
    }

    pub fn is_real(&self) -> bool {
        matches!(self.values, Values::Float(_))
    }

    /// The stored double of a present row, or NaN for a column of another kind.
    pub fn real(&self, row: usize) -> f64 {
        match self.values {
            Values::Float(values) => values[row],
            _ => f64::NAN,
        }
    }

    /// The stored integer of a present row, or zero for a column of another kind.
    pub fn integer(&self, row: usize) -> i128 {
        match self.values {
            Values::Signed(values) => values[row].into(),
            Values::Unsigned(values) => values[row].into(),
            _ => 0,
        }
    }

    /// The bits of a total in this column's own integer kind.
    pub fn fit(&self, total: i128) -> Option<u64> {
        match self.values {
            Values::Unsigned(_) => u64::try_from(total).ok(),
            _ => i64::try_from(total).ok().map(|value| value as u64),
        }
    }

    /// A 64-bit value that never decreases as the present key increases. Ties need the full key.
    pub fn prefix(&self, row: usize) -> Option<u64> {
        const SIGN: u64 = 1 << 63;
        if self.missing.is_some_and(|flags| flags[row] != 0) {
            return None;
        }
        match self.values {
            Values::Signed(values) => Some(values[row] as u64 ^ SIGN),
            Values::Unsigned(values) => Some(values[row]),
            Values::Float(values) => {
                let value = values[row];
                if value.is_nan() {
                    return None;
                }
                let bits = if value == 0.0 { 0 } else { value.to_bits() };
                Some(if bits & SIGN == 0 { bits | SIGN } else { !bits })
            }
            Values::Text(bytes, offsets) => {
                let text = &bytes[offsets[row] as usize..offsets[row + 1] as usize];
                let mut head = [0; 8];
                let shown = text.len().min(8);
                head[..shown].copy_from_slice(&text[..shown]);
                Some(u64::from_be_bytes(head))
            }
        }
    }
}

fn valid_offsets(offsets: &[i64], length: usize) -> bool {
    offsets[0] >= 0
        && offsets.windows(2).all(|pair| pair[0] <= pair[1])
        && offsets[offsets.len() - 1] as u64 <= length as u64
}

/// # Safety
/// Views addresses width descriptors whose buffers match their declared kind and rows,
/// and outlive the returned columns.
pub unsafe fn borrow_columns<'a>(
    views: *const ColumnView,
    width: usize,
    rows: usize,
) -> Option<Vec<Column<'a>>> {
    if views.is_null()
        || !views.is_aligned()
        || width == 0
        || width > isize::MAX as usize / std::mem::size_of::<ColumnView>()
        || rows >= isize::MAX as usize / 32
    {
        return None;
    }
    let mut columns = Vec::with_capacity(width);
    for view in slice::from_raw_parts(views, width) {
        let kind = u8::try_from(view.kind).ok()?;
        if view.values.is_null() || (kind != b't' && !view.values.cast::<u64>().is_aligned()) {
            return None;
        }
        let values = match kind {
            b'i' => Values::Signed(slice::from_raw_parts(view.values.cast(), rows)),
            b'u' => Values::Unsigned(slice::from_raw_parts(view.values.cast(), rows)),
            b'f' => Values::Float(slice::from_raw_parts(view.values.cast(), rows)),
            b't' if !view.offsets.is_null()
                && view.offsets.is_aligned()
                && view.length <= isize::MAX as usize =>
            {
                let offsets = slice::from_raw_parts(view.offsets, rows + 1);
                if !valid_offsets(offsets, view.length) {
                    return None;
                }
                Values::Text(slice::from_raw_parts(view.values, view.length), offsets)
            }
            _ => return None,
        };
        let missing = (!view.missing.is_null()).then(|| slice::from_raw_parts(view.missing, rows));
        columns.push(Column { values, missing });
    }
    Some(columns)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn integers_and_reals_compare_without_rounding() {
        let edge = 1i128 << 53;
        assert!(real_key(edge as f64) == Key::Integer(edge));
        assert!(real_key(edge as f64) != Key::Integer(edge + 1));
        assert!(real_key(-0.0) == real_key(0.0));
        let order = |a: Key, b: Key| {
            assert_eq!(a.compare(&b), b.compare(&a).reverse());
            a.compare(&b)
        };
        assert_eq!(order(Key::Integer(2), Key::Real(2.5)), Ordering::Less);
        assert_eq!(order(Key::Integer(3), Key::Real(2.5)), Ordering::Greater);
        assert_eq!(order(Key::Integer(-3), Key::Real(-2.5)), Ordering::Less);
        assert_eq!(order(Key::Integer(-2), Key::Real(-2.5)), Ordering::Greater);
        assert_eq!(
            order(Key::Integer(0), Key::Real(f64::INFINITY)),
            Ordering::Less
        );
        assert_eq!(
            order(Key::Integer(0), Key::Real(f64::NEG_INFINITY)),
            Ordering::Greater
        );
        assert_eq!(
            order(Key::Integer(i128::from(u64::MAX)), Key::Real(1e30)),
            Ordering::Less
        );
        assert_eq!(order(Key::Real(1.5), Key::Missing), Ordering::Less);
    }

    #[test]
    fn prefixes_never_contradict_the_full_key() {
        let reals = [
            f64::NEG_INFINITY,
            -1e300,
            -1.0,
            -0.0,
            0.0,
            5e-324,
            1.0,
            f64::INFINITY,
        ];
        let signed = [i64::MIN, -1, 0, 1, i64::MAX];
        let words = "abcdefgh1abcdefgh2b\0";
        let offsets = [0, 0, 9, 18, 19, 20];
        for (column, rows) in [
            (
                Column {
                    values: Values::Float(&reals),
                    missing: None,
                },
                reals.len(),
            ),
            (
                Column {
                    values: Values::Signed(&signed),
                    missing: None,
                },
                signed.len(),
            ),
            (
                Column {
                    values: Values::Text(words.as_bytes(), &offsets),
                    missing: None,
                },
                5,
            ),
        ] {
            for a in 0..rows {
                for b in 0..rows {
                    let prefixes = column.prefix(a).cmp(&column.prefix(b));
                    if prefixes != Ordering::Equal {
                        assert_eq!(prefixes, column.key(a).compare(&column.key(b)));
                    }
                }
            }
        }
    }
}
