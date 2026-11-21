//! Two-stage least squares in orthogonal instrument coordinates.
use std::slice;

const INVALID: i32 = 1;
const RANK_DEFICIENT: i32 = 2;
const NUMERICAL_ERROR: i32 = 3;

// Solves on scaled columns with column pivoting. Transforms all RHS columns in
// the same order, leaving the leading rows in Q-transpose coordinates.
fn factor(a: &mut [Vec<f64>], rhs: &mut [Vec<f64>]) -> Result<(Vec<usize>, Vec<f64>), i32> {
    let n = a[0].len();
    let k = a.len();
    let mut order: Vec<_> = (0..k).collect();
    let scales: Vec<_> = a
        .iter()
        .map(|col| col.iter().fold(0.0_f64, |m, x| m.max(x.abs())))
        .collect();
    for (col, scale) in a.iter_mut().zip(&scales) {
        if *scale == 0.0 {
            return Err(RANK_DEFICIENT);
        }
        for x in col {
            *x /= scale;
        }
    }
    let mut tolerance = 0.0;
    for j in 0..k {
        let norm = |c: &[f64]| c[j..].iter().map(|x| x * x).sum::<f64>().sqrt();
        let (pivot, length) = (j..k)
            .map(|i| (i, norm(&a[i])))
            .max_by(|x, y| x.1.total_cmp(&y.1))
            .ok_or(INVALID)?;
        if j == 0 {
            tolerance = length * (n.max(k) as f64) * f64::EPSILON;
        }
        if length <= tolerance {
            return Err(RANK_DEFICIENT);
        }
        a.swap(j, pivot);
        order.swap(j, pivot);
        let (left, trailing) = a.split_at_mut(j + 1);
        let column = &mut left[j];
        let diagonal = -length.copysign(column[j]);
        let first = column[j] - diagonal;
        let tau = -first / diagonal;
        for x in &mut column[j + 1..] {
            *x /= first;
        }
        column[j] = diagonal;
        for target in trailing.iter_mut().chain(rhs.iter_mut()) {
            let step = tau
                * (target[j]
                    + column[j + 1..]
                        .iter()
                        .zip(&target[j + 1..])
                        .map(|(v, x)| v * x)
                        .sum::<f64>());
            target[j] -= step;
            for (x, v) in target[j + 1..].iter_mut().zip(&column[j + 1..]) {
                *x -= step * v;
            }
        }
    }
    Ok((order, scales))
}

fn fit(n: usize, k: usize, z: &[f64], x: &[f64], y: &[f64]) -> Result<Vec<f64>, i32> {
    if !y.iter().chain(z).chain(x).all(|a| a.is_finite()) {
        return Err(INVALID);
    }
    let mut instruments: Vec<_> = z.chunks_exact(n).map(|c| c.to_vec()).collect();
    let q = instruments.len();
    let mut rhs: Vec<_> = x.chunks_exact(n).map(|c| c.to_vec()).collect();
    rhs.push(y.to_vec());
    factor(&mut instruments, &mut rhs)?;
    drop(instruments);
    for column in &mut rhs {
        column.truncate(q);
    }
    let (design, outcome) = rhs.split_at_mut(k);
    // The projection of a regressor orthogonal to the instruments can contain
    // only rounding noise. Scaling this noise to unit size hides nonidentification.
    for (projected, original) in design.iter().zip(x.chunks_exact(n)) {
        let scale = original.iter().fold(0.0_f64, |m, x| m.max(x.abs()));
        if scale == 0.0
            || projected
                .iter()
                .all(|v| v.abs() / scale <= n as f64 * f64::EPSILON)
        {
            return Err(RANK_DEFICIENT);
        }
    }
    let (order, scales) = factor(design, outcome)?;
    let projected = &mut outcome[0];
    let mut beta = vec![0.0; k];
    for row in (0..k).rev() {
        let tail = (row + 1..k)
            .map(|col| design[col][row] * projected[col])
            .sum::<f64>();
        projected[row] = (projected[row] - tail) / design[row][row];
        beta[order[row]] = projected[row] / scales[order[row]];
    }
    if beta.iter().all(|b| b.is_finite()) {
        Ok(beta)
    } else {
        Err(NUMERICAL_ERROR)
    }
}

#[no_mangle]
pub extern "C" fn arboris_estimation_abi() -> u32 {
    1
}

/// # Safety
/// Pointers must refer to aligned, valid buffers of the given lengths. Inputs
/// are column-major: X includes exogenous and endogenous regressors; Z includes
/// exogenous and excluded instruments. The output has k writable doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_iv(
    n: usize,
    k: usize,
    q: usize,
    y: *const f64,
    x: *const f64,
    z: *const f64,
    out: *mut f64,
) -> i32 {
    let valid_len = |cols| {
        n.checked_mul(cols)
            .filter(|len| *len <= (isize::MAX as usize) / 8)
    };
    let (Some(nx), Some(nz)) = (valid_len(k), valid_len(q)) else {
        return INVALID;
    };
    if k == 0 || q < k || n < q || y.is_null() || x.is_null() || z.is_null() || out.is_null() {
        return INVALID;
    }
    match std::panic::catch_unwind(|| {
        fit(
            n,
            k,
            slice::from_raw_parts(z, nz),
            slice::from_raw_parts(x, nx),
            slice::from_raw_parts(y, n),
        )
    }) {
        Ok(Ok(beta)) => {
            std::ptr::copy_nonoverlapping(beta.as_ptr(), out, k);
            0
        }
        Ok(Err(code)) => code,
        Err(_) => NUMERICAL_ERROR,
    }
}
