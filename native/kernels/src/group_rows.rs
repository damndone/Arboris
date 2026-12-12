use std::slice;

fn accumulate(
    values: &[f64],
    width: usize,
    fortran: bool,
    codes: &[usize],
    weights: Option<&[f64]>,
    sums: &mut [f64],
) {
    sums.fill(0.0);
    let (stride, step) = if fortran {
        (1, codes.len())
    } else {
        (width, 1)
    };
    for (i, &code) in codes.iter().enumerate() {
        let row = &mut sums[code * width..(code + 1) * width];
        let scale = weights.map_or(1.0, |v| v[i]);
        for (j, slot) in row.iter_mut().enumerate() {
            *slot += values[i * stride + j * step] * scale;
        }
    }
}

/// Row-ordered np.add.at into a zeroed C-order group matrix.
/// # Safety
/// Values holds rows * width doubles. Codes has rows dense zero-based IDs.
/// Non-null weights addresses rows doubles. Out holds groups * width doubles
/// disjoint from all input buffers.
#[no_mangle]
pub unsafe extern "C" fn arboris_grouped_sums(
    values: *const f64,
    rows: usize,
    width: usize,
    fortran: u8,
    codes: *const usize,
    weights: *const f64,
    groups: usize,
    out: *mut f64,
) -> i32 {
    if width == 0 || rows.max(groups) > isize::MAX as usize / 8 / width {
        return 1;
    }
    let codes = slice::from_raw_parts(codes, rows);
    if codes.iter().any(|&code| code >= groups) {
        return 1;
    }
    let values = slice::from_raw_parts(values, rows * width);
    let scales = (!weights.is_null()).then(|| slice::from_raw_parts(weights, rows));
    let sums = slice::from_raw_parts_mut(out, groups * width);
    super::guarded(std::panic::AssertUnwindSafe(|| {
        accumulate(values, width, fortran != 0, codes, scales, sums)
    }))
}

fn means(sums: &mut [f64], width: usize, counts: &[usize]) {
    for (row, &count) in sums.chunks_exact_mut(width).zip(counts) {
        for value in row {
            *value /= count as f64;
        }
    }
}

/// Alternating row and period projection with a single absolute stopping test
/// over the entire matrix. Status 2 requests NumPy, 3 denotes nonconvergence.
/// # Safety
/// Matrix owns rows * width disjoint writable C-order doubles. Each dense
/// code buffer holds rows aligned machine words.
#[no_mangle]
pub unsafe extern "C" fn arboris_center_two_way(
    matrix: *mut f64,
    rows: usize,
    width: usize,
    units: *const usize,
    n_units: usize,
    periods: *const usize,
    n_periods: usize,
    tolerance: f64,
    limit: usize,
) -> i32 {
    if width == 0 || rows > isize::MAX as usize / 8 / width || n_units.max(n_periods) > rows {
        return 1;
    }
    let units = slice::from_raw_parts(units, rows);
    let periods = slice::from_raw_parts(periods, rows);
    let matrix = slice::from_raw_parts_mut(matrix, rows * width);
    let mut result = 2;
    let status = super::guarded(std::panic::AssertUnwindSafe(|| {
        let mut unit_counts = vec![0usize; n_units];
        let mut period_counts = vec![0usize; n_periods];
        for (&unit, &period) in units.iter().zip(periods) {
            if unit >= n_units || period >= n_periods {
                return;
            }
            unit_counts[unit] += 1;
            period_counts[period] += 1;
        }
        if unit_counts.contains(&0) || period_counts.contains(&0) {
            return;
        }
        let mut first = vec![0.0; n_units * width];
        let mut second = vec![0.0; n_periods * width];
        for _ in 0..limit {
            accumulate(matrix, width, false, units, None, &mut first);
            means(&mut first, width, &unit_counts);
            second.fill(0.0);
            for (row, (&unit, &period)) in matrix.chunks_exact(width).zip(units.iter().zip(periods))
            {
                for (j, &value) in row.iter().enumerate() {
                    second[period * width + j] += value - first[unit * width + j];
                }
            }
            means(&mut second, width, &period_counts);
            let mut change = 0.0_f64;
            for (row, (&unit, &period)) in matrix
                .chunks_exact_mut(width)
                .zip(units.iter().zip(periods))
            {
                for (j, value) in row.iter_mut().enumerate() {
                    let next = *value - first[unit * width + j] - second[period * width + j];
                    let delta = (next - *value).abs();
                    if !delta.is_finite() {
                        return;
                    }
                    change = change.max(delta);
                    *value = next;
                }
            }
            if change < tolerance {
                result = 0;
                return;
            }
        }
        result = 3;
    }));
    if status == 0 {
        result
    } else {
        status
    }
}
