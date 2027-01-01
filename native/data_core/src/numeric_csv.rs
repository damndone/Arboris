use std::{slice, str};

fn number(field: &str, kind: &mut u8) -> Option<f64> {
    let digits = field.strip_prefix('-').unwrap_or(field).as_bytes();
    if *kind > 1
        || !digits.first()?.is_ascii_digit()
        || (digits[0] == b'0' && digits.get(1).is_some_and(u8::is_ascii_digit))
    {
        return None;
    }
    let value = field.parse::<f64>().ok()?;
    if value.abs() >= (1_u64 << 53) as f64 {
        return None;
    }
    if *kind == 0 && !digits.iter().all(u8::is_ascii_digit) {
        *kind = 1;
    }
    Some(value)
}

fn parse(
    data: &str,
    rows: usize,
    values: &mut [f64],
    kinds: &mut [u8],
    labels: &mut [[u32; 2]],
    capacity: usize,
) -> Option<()> {
    let mut words = vec![Vec::new(); kinds.len()];
    let mut lines = data.lines();
    for row in 0..rows {
        let mut fields = lines.next()?.split(',');
        for (col, kind) in kinds.iter_mut().enumerate() {
            let field = fields.next()?;
            let slot = &mut values[col * rows + row];
            if field.as_bytes().first()?.is_ascii_alphabetic() {
                if row != 0 && *kind < 2 {
                    return None;
                }
                let dictionary = &mut words[col];
                let code = match dictionary.iter().position(|&word| word == field) {
                    Some(code) => code,
                    None => {
                        let code = dictionary.len();
                        if code >= capacity || !field.bytes().all(|b| b.is_ascii_alphabetic()) {
                            return None;
                        }
                        let at = field.as_ptr() as usize - data.as_ptr() as usize;
                        labels[col * capacity + code] = [at as u32, field.len() as u32];
                        dictionary.push(field);
                        *kind = code as u8 + 2;
                        code
                    }
                };
                *slot = code as f64;
            } else {
                *slot = number(field, kind)?;
            }
        }
        if fields.next().is_some() {
            return None;
        }
    }
    lines.next().is_none().then_some(())
}

/// # Safety
/// The input contains len bytes after the header. Disjoint aligned output buffers hold
/// rows * width doubles in column order, width kind bytes and capacity * width pairs
/// of byte offsets and lengths. Only a return value of 1 makes the outputs usable.
/// Kinds 0 and 1 are integers and decimals. Higher values encode the label count plus one.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_csv_numbers(
    input: *const u8,
    len: usize,
    rows: usize,
    width: usize,
    values: *mut f64,
    kinds: *mut u8,
    labels: *mut [u32; 2],
    capacity: usize,
) -> i32 {
    if input.is_null()
        || values.is_null()
        || kinds.is_null()
        || labels.is_null()
        || !values.is_aligned()
        || !labels.is_aligned()
        || rows == 0
        || width == 0
        || !(1..=254).contains(&capacity)
        || len > u32::MAX as usize
        || len > isize::MAX as usize
        || rows.saturating_mul(width) > len
        || rows.saturating_mul(width) > isize::MAX as usize / 8
        || width.saturating_mul(capacity) > isize::MAX as usize / 8
        || width > isize::MAX as usize / std::mem::size_of::<Vec<&str>>()
    {
        return 0;
    }
    let Ok(data) = str::from_utf8(slice::from_raw_parts(input, len)) else {
        return 0;
    };
    let values = slice::from_raw_parts_mut(values, rows * width);
    let kinds = slice::from_raw_parts_mut(kinds, width);
    kinds.fill(0);
    let labels = slice::from_raw_parts_mut(labels, width * capacity);
    parse(data, rows, values, kinds, labels, capacity).is_some() as i32
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_ends_and_kinds_in_column_order() {
        let data = "0.30000000000000004,Oak,-1\r\n-0,Elm,2\n3,Oak,0";
        let mut values = [0.; 9];
        let mut kinds = [0; 3];
        let mut labels = [[0; 2]; 6];
        parse(data, 3, &mut values, &mut kinds, &mut labels, 2).unwrap();
        assert_eq!(kinds, [1, 3, 0]);
        assert_eq!(values[0].to_bits(), 0.30000000000000004_f64.to_bits());
        assert_eq!(values[1].to_bits(), (-0.0_f64).to_bits());
        assert_eq!(values[2..], [3., 0., 1., 0., -1., 2., 0.]);
        for (item, word) in labels[2..4].iter().zip(["Oak", "Elm"]) {
            let [start, size] = *item;
            assert_eq!(&data[start as usize..(start + size) as usize], word);
        }
    }

    #[test]
    fn delegate_uncertain_cells_or_source_shape() {
        for data in [
            "01",
            "1,2",
            "1\n2",
            "1\r",
            "-01",
            "1 2",
            "1e400",
            "9007199254740992",
            "9007199254740993.0",
            "1e20",
            "\"1\"",
            "0\0",
            "-inf",
            "9_5",
            "",
        ] {
            assert!(parse(data, 1, &mut [0.], &mut [0], &mut [[0; 2]], 1).is_none());
        }
        for data in ["a\nb", "a\n2", "2\na", "1\n", "1\n\n"] {
            assert!(parse(data, 2, &mut [0.; 2], &mut [0], &mut [[0; 2]], 1).is_none());
        }
    }
}
