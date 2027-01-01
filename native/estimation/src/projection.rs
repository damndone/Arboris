use super::{factor, form_q, solve, INVALID, NUMERICAL_ERROR};
use std::slice;

/// Rows of (X'X)^-1 X' from the coefficient map R^-1 and the orthonormal columns Q.
pub(super) fn write_rows(
    map: &[Vec<f64>],
    basis: &[Vec<f64>],
    n: usize,
    out: &mut [f64],
) -> Result<(), i32> {
    for (i, row) in out.chunks_exact_mut(n).enumerate() {
        row.fill(0.0);
        for (column, q) in map.iter().zip(basis) {
            for (value, weight) in row.iter_mut().zip(q) {
                *value += column[i] * weight;
            }
        }
    }
    if out.iter().all(|v| v.is_finite()) {
        Ok(())
    } else {
        Err(NUMERICAL_ERROR)
    }
}

fn project(n: usize, x: &[f64], out: &mut [f64]) -> Result<(), i32> {
    if !x.iter().all(|v| v.is_finite()) {
        return Err(INVALID);
    }
    let mut design: Vec<_> = x.chunks_exact(n).map(<[f64]>::to_vec).collect();
    let k = design.len();
    let (order, scales) = factor(&mut design, &mut [])?;
    let map: Vec<_> = (0..k)
        .map(|j| {
            let mut unit = vec![0.0; k];
            unit[j] = 1.0;
            solve(&design, &order, &scales, &mut unit)
        })
        .collect();
    form_q(&mut design, &mut []);
    write_rows(&map, &design, n, out)
}

/// # Safety
/// X is an aligned, readable column-major n*k matrix. Output is a disjoint, aligned
/// writable buffer of k*n entries, filled row-major with (X'X)^-1 X'.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_projection(
    n: usize,
    k: usize,
    x: *const f64,
    out: *mut f64,
) -> i32 {
    let Some(size) = n.checked_mul(k).filter(|v| *v <= isize::MAX as usize / 8) else {
        return INVALID;
    };
    if k == 0 || n < k || x.is_null() || out.is_null() {
        return INVALID;
    }
    match std::panic::catch_unwind(|| {
        project(
            n,
            slice::from_raw_parts(x, size),
            slice::from_raw_parts_mut(out, size),
        )
    }) {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => NUMERICAL_ERROR,
    }
}
