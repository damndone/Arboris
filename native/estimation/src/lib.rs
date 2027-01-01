//! Two-stage least squares in orthogonal instrument coordinates.
use std::slice;

const INVALID: i32 = 1;
const RANK_DEFICIENT: i32 = 2;
const NUMERICAL_ERROR: i32 = 3;

fn factor(a: &mut [Vec<f64>], rhs: &mut [Vec<f64>]) -> Result<(Vec<usize>, Vec<f64>), i32> {
    factor_columns(a, rhs)
}

fn factor_columns(
    a: &mut [Vec<f64>],
    rhs: &mut [impl AsMut<[f64]>],
) -> Result<(Vec<usize>, Vec<f64>), i32> {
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
        for target in trailing
            .iter_mut()
            .map(Vec::as_mut_slice)
            .chain(rhs.iter_mut().map(AsMut::as_mut))
        {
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

fn solve(r: &[Vec<f64>], order: &[usize], scales: &[f64], rhs: &mut [f64]) -> Vec<f64> {
    let k = order.len();
    let mut out = vec![0.0; k];
    for row in (0..k).rev() {
        let tail = (row + 1..k).map(|col| r[col][row] * rhs[col]).sum::<f64>();
        rhs[row] = (rhs[row] - tail) / r[row][row];
        out[order[row]] = rhs[row] / scales[order[row]];
    }
    out
}

fn inverse_bread(design: &[Vec<f64>], order: &[usize], scales: &[f64], out: &mut [f64]) {
    inverse_bread_with(design, order, scales, out, |_| {});
}

fn inverse_bread_with(
    design: &[Vec<f64>],
    order: &[usize],
    scales: &[f64],
    out: &mut [f64],
    mut record: impl FnMut(Vec<f64>),
) {
    let k = order.len();
    out.fill(0.0);
    for j in 0..k {
        let mut unit = vec![0.0; k];
        unit[j] = 1.0;
        let col = solve(design, order, scales, &mut unit);
        for a in 0..k {
            for b in 0..k {
                out[a * k + b] += col[a] * col[b];
            }
        }
        record(col);
    }
}

struct Moments<'a> {
    scores: &'a mut [f64],
    inverse_bread: &'a mut [f64],
}

struct FirstStages<'a> {
    included: usize,
    coefficients: &'a mut [f64],
    residuals: &'a mut [f64],
    bread: &'a mut [f64],
    resolved: &'a mut [u8],
}

fn fit(
    n: usize,
    k: usize,
    z: &[f64],
    x: &[f64],
    y: Option<&[f64]>,
    moments: Option<Moments<'_>>,
    mut first: Option<FirstStages<'_>>,
) -> Result<Vec<f64>, i32> {
    if !y
        .unwrap_or_default()
        .iter()
        .chain(z)
        .chain(x)
        .all(|a| a.is_finite())
    {
        return Err(INVALID);
    }
    let mut instruments: Vec<_> = z.chunks_exact(n).map(|c| c.to_vec()).collect();
    let q = instruments.len();
    let mut rhs = Vec::new();
    let mut projection_rhs: Vec<&mut [f64]> = if let Some(outcome) = y {
        rhs = x.chunks_exact(n).map(|column| column.to_vec()).collect();
        rhs.push(outcome.to_vec());
        rhs.iter_mut().map(Vec::as_mut_slice).collect()
    } else {
        let output = std::mem::take(&mut first.as_mut().ok_or(INVALID)?.residuals);
        output.copy_from_slice(x);
        output.chunks_exact_mut(n).collect()
    };
    let (z_order, z_scales) = factor_columns(&mut instruments, &mut projection_rhs)?;
    let first_stages = (moments.is_some() || first.is_some()).then(|| {
        projection_rhs[..k]
            .iter()
            .map(|column| solve(&instruments, &z_order, &z_scales, &mut column[..q].to_vec()))
            .collect::<Vec<_>>()
    });
    let projected = |coefficients: &[f64], i: usize| {
        coefficients
            .iter()
            .zip(z.chunks_exact(n))
            .map(|(b, col)| b * col[i])
            .sum::<f64>()
    };
    if let (Some(out), Some(stages)) = (first.as_mut(), first_stages.as_ref()) {
        inverse_bread(&instruments, &z_order, &z_scales, out.bread);
        if !out.bread.iter().all(|v| v.is_finite()) {
            return Err(NUMERICAL_ERROR);
        }
        for (offset, coefficients) in stages[out.included..].iter().enumerate() {
            out.coefficients[offset * q..(offset + 1) * q].copy_from_slice(coefficients);
            let j = out.included + offset;
            let norm = |column: &[f64]| column.iter().fold(0.0_f64, |s, &x| s.hypot(x));
            out.resolved[offset] = (norm(&projection_rhs[j][q..])
                > (n as f64 * f64::EPSILON) * norm(&x[j * n..(j + 1) * n]))
                as u8;
            if y.is_none() {
                for i in 0..n {
                    projection_rhs[j][i] = x[j * n + i] - projected(coefficients, i);
                }
            }
        }
    }
    let Some(y) = y else {
        return Ok(Vec::new());
    };
    drop(instruments);
    drop(projection_rhs);
    for column in &mut rhs {
        column.truncate(q);
    }
    let (design, outcome) = rhs.split_at_mut(k);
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
    let beta = solve(design, &order, &scales, &mut outcome[0]);
    if let (Some(out), Some(stages)) = (moments, first_stages) {
        for i in 0..n {
            let residual = y[i] - (0..k).map(|j| x[j * n + i] * beta[j]).sum::<f64>();
            for j in 0..k {
                let projected = projected(&stages[j], i);
                out.scores[i * k + j] = projected * residual;
                if let Some(table) = first.as_mut() {
                    if j >= table.included {
                        table.residuals[(j - table.included) * n + i] = x[j * n + i] - projected;
                    }
                }
            }
        }
        inverse_bread(design, &order, &scales, out.inverse_bread);
        if !out
            .scores
            .iter()
            .chain(out.inverse_bread.iter())
            .all(|v| v.is_finite())
        {
            return Err(NUMERICAL_ERROR);
        }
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
    arboris_estimation_iv_moments(
        n,
        k,
        q,
        y,
        x,
        z,
        out,
        std::ptr::null_mut(),
        std::ptr::null_mut(),
    )
}

/// # Safety
/// Inputs and coefficient output follow arboris_estimation_iv. If requested,
/// scores (n*k) and inverse bread (k*k) must be aligned, disjoint writable
/// row-major buffers. Both optional pointers must be supplied together.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_iv_moments(
    n: usize,
    k: usize,
    q: usize,
    y: *const f64,
    x: *const f64,
    z: *const f64,
    out: *mut f64,
    scores: *mut f64,
    inverse_bread: *mut f64,
) -> i32 {
    arboris_estimation_iv_stages(
        n,
        k,
        q,
        k,
        y,
        x,
        z,
        out,
        scores,
        inverse_bread,
        std::ptr::null_mut(),
        std::ptr::null_mut(),
        std::ptr::null_mut(),
        std::ptr::null_mut(),
    )
}

/// # Safety
/// Inputs and second-stage output follow arboris_estimation_iv_moments. For
/// m=k-included endogenous columns, stage buffers must all be supplied with
/// second-stage moments: coefficients (m*q), residuals (m*n), common inverse
/// bread (q*q) and m bytes indicating numerically resolved residual variation.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_iv_stages(
    n: usize,
    k: usize,
    q: usize,
    included: usize,
    y: *const f64,
    x: *const f64,
    z: *const f64,
    out: *mut f64,
    scores: *mut f64,
    inverse_bread: *mut f64,
    coefficients: *mut f64,
    residuals: *mut f64,
    instrument_bread: *mut f64,
    resolved: *mut u8,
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
    if scores.is_null() != inverse_bread.is_null() {
        return INVALID;
    }
    if included > k {
        return INVALID;
    }
    let m = k - included;
    if [
        coefficients.is_null(),
        residuals.is_null(),
        instrument_bread.is_null(),
        resolved.is_null(),
    ]
    .iter()
    .any(|&absent| absent != (m == 0))
        || (m > 0 && (n <= q || scores.is_null()))
    {
        return INVALID;
    }
    match std::panic::catch_unwind(|| {
        fit(
            n,
            k,
            slice::from_raw_parts(z, nz),
            slice::from_raw_parts(x, nx),
            Some(slice::from_raw_parts(y, n)),
            if scores.is_null() {
                None
            } else {
                Some(Moments {
                    scores: slice::from_raw_parts_mut(scores, nx),
                    inverse_bread: slice::from_raw_parts_mut(inverse_bread, k * k),
                })
            },
            (m > 0).then(|| FirstStages {
                included,
                coefficients: slice::from_raw_parts_mut(coefficients, m * q),
                residuals: slice::from_raw_parts_mut(residuals, m * n),
                bread: slice::from_raw_parts_mut(instrument_bread, q * q),
                resolved: slice::from_raw_parts_mut(resolved, m),
            }),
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

/// # Safety
/// Supply column-major endogenous (n*m) and instrument (n*q) arrays,
/// followed by disjoint m*q, m*n, q*q and m-element first-stage outputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_first_stages(
    n: usize,
    m: usize,
    q: usize,
    endogenous: *const f64,
    z: *const f64,
    coefficients: *mut f64,
    residuals: *mut f64,
    bread: *mut f64,
    resolved: *mut u8,
) -> i32 {
    if m == 0
        || m > q
        || q >= n
        || endogenous.is_null()
        || z.is_null()
        || coefficients.is_null()
        || residuals.is_null()
        || bread.is_null()
        || resolved.is_null()
    {
        return INVALID;
    }
    let Some(nq) = n.checked_mul(q).filter(|&v| v <= isize::MAX as usize / 8) else {
        return INVALID;
    };
    match std::panic::catch_unwind(|| {
        fit(
            n,
            m,
            slice::from_raw_parts(z, nq),
            slice::from_raw_parts(endogenous, n * m),
            None,
            None,
            Some(FirstStages {
                included: 0,
                coefficients: slice::from_raw_parts_mut(coefficients, m * q),
                residuals: slice::from_raw_parts_mut(residuals, m * n),
                bread: slice::from_raw_parts_mut(bread, q * q),
                resolved: slice::from_raw_parts_mut(resolved, m),
            }),
        )
    }) {
        Ok(Ok(_)) => 0,
        Ok(Err(code)) => code,
        Err(_) => NUMERICAL_ERROR,
    }
}

/// # Safety
/// Supply aligned, disjoint buffers: column-major X (n*k), y (n), optional
/// positive analytic weights (n), and writable coefficients (k).
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_linear(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    weights: *const f64,
    out: *mut f64,
) -> i32 {
    linear(n, k, y, x, weights, out, None)
}

/// # Safety
/// Supply the same X, y and coefficient storage as arboris_estimation_linear.
/// Additional disjoint, writable buffers contain row-major scores (n*k),
/// inverse total bread (k*k) and the diagonal of the unweighted OLS hat matrix (n).
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_ols_moments(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    out: *mut f64,
    scores: *mut f64,
    bread: *mut f64,
    leverage: *mut f64,
) -> i32 {
    if scores.is_null() || bread.is_null() || leverage.is_null() {
        return INVALID;
    }
    linear(
        n,
        k,
        y,
        x,
        std::ptr::null(),
        out,
        Some(LinearInference::Ols {
            rows: OlsRows::Scores(scores, leverage),
            bread,
            projection: std::ptr::null_mut(),
        }),
    )
}

/// # Safety
/// X is column-major n*k, y and residuals have n entries, beta has k and
/// bread has k*k. Outputs must be aligned, writable and disjoint from inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_ols_residual_bread(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    beta: *mut f64,
    residuals: *mut f64,
    bread: *mut f64,
) -> i32 {
    arboris_estimation_ols_projection(n, k, y, x, beta, residuals, bread, std::ptr::null_mut())
}

/// # Safety
/// Same buffers as arboris_estimation_ols_residual_bread. A non-null projection
/// must be disjoint, aligned and writable for k*n row-major entries.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_ols_projection(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    beta: *mut f64,
    residuals: *mut f64,
    bread: *mut f64,
    projection: *mut f64,
) -> i32 {
    if residuals.is_null() || bread.is_null() || n <= k {
        return INVALID;
    }
    linear(
        n,
        k,
        y,
        x,
        std::ptr::null(),
        beta,
        Some(LinearInference::Ols {
            rows: OlsRows::Residuals(residuals),
            bread,
            projection,
        }),
    )
}

#[derive(Clone, Copy)]
enum OlsRows {
    Residuals(*mut f64),
    Scores(*mut f64, *mut f64),
}

enum LinearInference {
    Ols {
        rows: OlsRows,
        bread: *mut f64,
        projection: *mut f64,
    },
    Homoskedastic {
        residual_df: usize,
        slope_ranges: *const f64,
        covariance: *mut f64,
    },
}

/// # Safety
/// Supply aligned, disjoint buffers for within-transformed X (n*k column-major),
/// y (n), original slope ranges (k), coefficients (k), and slope covariance (k*k).
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_within_slopes(
    n: usize,
    k: usize,
    absorbed_rank: usize,
    y: *const f64,
    x: *const f64,
    slope_ranges: *const f64,
    out: *mut f64,
    covariance: *mut f64,
) -> i32 {
    if slope_ranges.is_null()
        || covariance.is_null()
        || absorbed_rank == 0
        || k >= n
        || absorbed_rank >= n - k
    {
        return INVALID;
    }
    linear(
        n,
        k,
        y,
        x,
        std::ptr::null(),
        out,
        Some(LinearInference::Homoskedastic {
            residual_df: n - k - absorbed_rank,
            slope_ranges,
            covariance,
        }),
    )
}

fn form_q(design: &mut [Vec<f64>], leverage: &mut [f64]) {
    leverage.fill(0.0);
    for j in (0..design.len()).rev() {
        let (leading, trailing) = design.split_at_mut(j + 1);
        let column = &mut leading[j];
        let tail = &column[j + 1..];
        let tau = 2.0 / (1.0 + tail.iter().map(|v| v * v).sum::<f64>());
        for q in trailing {
            let step = tau
                * (q[j]
                    + tail
                        .iter()
                        .zip(&q[j + 1..])
                        .map(|(v, x)| v * x)
                        .sum::<f64>());
            q[j] -= step;
            for (x, v) in q[j + 1..].iter_mut().zip(tail) {
                *x -= step * v;
            }
        }
        column[..j].fill(0.0);
        column[j] = 1.0 - tau;
        for v in &mut column[j + 1..] {
            *v *= -tau;
        }
    }
    for column in design {
        for (h, v) in leverage.iter_mut().zip(column) {
            *h += *v * *v;
        }
    }
}

unsafe fn linear(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    weights: *const f64,
    out: *mut f64,
    moments: Option<LinearInference>,
) -> i32 {
    let Some(nx) = n.checked_mul(k) else {
        return INVALID;
    };
    if k == 0
        || n < k
        || nx > isize::MAX as usize / 8
        || y.is_null()
        || x.is_null()
        || out.is_null()
    {
        return INVALID;
    }
    match std::panic::catch_unwind(|| {
        let y = slice::from_raw_parts(y, n);
        let x = slice::from_raw_parts(x, nx);
        if !y.iter().chain(x).all(|v| v.is_finite()) {
            return Err(INVALID);
        }
        let mut design: Vec<_> = x.chunks_exact(n).map(|c| c.to_vec()).collect();
        let mut rhs = [y.to_vec()];
        if !weights.is_null() {
            let weights = slice::from_raw_parts(weights, n);
            if !weights.iter().all(|w| w.is_finite() && *w > 0.0) {
                return Err(INVALID);
            }
            let max_root = weights.iter().copied().fold(0.0_f64, f64::max).sqrt();
            let roots: Vec<_> = weights.iter().map(|w| w.sqrt() / max_root).collect();
            for column in design.iter_mut().chain(&mut rhs) {
                for (value, root) in column.iter_mut().zip(&roots) {
                    *value *= root;
                }
            }
        }
        let (order, scales) = factor(&mut design, &mut rhs)?;
        let beta = solve(&design, &order, &scales, &mut rhs[0]);
        if !beta.iter().all(|v| v.is_finite()) {
            return Err(NUMERICAL_ERROR);
        }
        if let Some(LinearInference::Ols {
            rows,
            bread,
            projection,
        }) = moments
        {
            let residual_only = matches!(rows, OlsRows::Residuals(_));
            let (target, leverage): (_, &mut [f64]) = match rows {
                OlsRows::Residuals(residuals) => (slice::from_raw_parts_mut(residuals, n), &mut []),
                OlsRows::Scores(scores, hats) => (
                    slice::from_raw_parts_mut(scores, nx),
                    slice::from_raw_parts_mut(hats, n),
                ),
            };
            if residual_only || !projection.is_null() {
                let norm = |v: &[f64]| v.iter().fold(0.0_f64, |s, x| s.hypot(*x));
                if norm(&rhs[0][k..]) <= (n as f64 * f64::EPSILON) * norm(y) {
                    return Err(4);
                }
            }
            let bread = slice::from_raw_parts_mut(bread, k * k);
            let mut map = Vec::new();
            inverse_bread_with(&design, &order, &scales, bread, |col| {
                if !projection.is_null() {
                    map.push(col);
                }
            });
            if !residual_only || !projection.is_null() {
                form_q(&mut design, leverage);
            }
            if !projection.is_null() {
                let pinv = slice::from_raw_parts_mut(projection, nx);
                projection::write_rows(&map, &design, n, pinv)?;
            }
            let width = if residual_only { 1 } else { k };
            for (i, row) in target.chunks_exact_mut(width).enumerate() {
                let residual = y[i] - (0..k).map(|j| x[j * n + i] * beta[j]).sum::<f64>();
                if residual_only {
                    row[0] = residual;
                } else {
                    for (j, score) in row.iter_mut().enumerate() {
                        *score = x[j * n + i] * residual;
                    }
                }
            }
            if !target
                .iter()
                .chain(bread.iter())
                .chain(leverage.iter())
                .all(|v| v.is_finite())
            {
                return Err(NUMERICAL_ERROR);
            }
        }
        if let Some(LinearInference::Homoskedastic {
            residual_df,
            slope_ranges,
            covariance,
        }) = moments
        {
            let residual_norm = rhs[0][k..].iter().fold(0.0_f64, |norm, &v| norm.hypot(v));
            let sigma = residual_norm / (residual_df as f64).sqrt();
            let cov = slice::from_raw_parts_mut(covariance, k * k);
            inverse_bread(&design, &order, &scales, cov);
            let ranges = slice::from_raw_parts(slope_ranges, k);
            for (j, &span) in ranges.iter().enumerate() {
                let noise = span * (f64::EPSILON * n as f64) * (n as f64).sqrt();
                let diagonal = cov[j * k + j];
                if diagonal <= 0.0 || !diagonal.is_finite() {
                    return Err(NUMERICAL_ERROR);
                }
                if !noise.is_finite() || diagonal.sqrt() * noise >= 1.0 {
                    return Err(6);
                }
            }
            for v in cov.iter_mut() {
                *v = (*v * sigma) * sigma;
                if !v.is_finite() {
                    return Err(NUMERICAL_ERROR);
                }
            }
            if residual_norm > 0.0 && (0..k).any(|j| cov[j * k + j] <= 0.0) {
                return Err(NUMERICAL_ERROR);
            }
        }
        std::ptr::copy_nonoverlapping(beta.as_ptr(), out, k);
        Ok(())
    }) {
        Ok(Ok(())) => 0,
        Ok(Err(code)) => code,
        Err(_) => NUMERICAL_ERROR,
    }
}

mod finite_change;
mod poisson;
mod projection;
mod wald;
mod within;
