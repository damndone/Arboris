use super::{factor, inverse_bread, solve, INVALID, NUMERICAL_ERROR};
use std::slice;

const FINITE_MAXIMUM_UNCERTIFIED: i32 = 4;

struct Information<'a> {
    scores: Option<&'a mut [f64]>,
    inverse_bread: &'a mut [f64],
}

fn fit(
    y: &[f64],
    x: &[f64],
    k: usize,
    moments: Option<Information<'_>>,
) -> Result<(Vec<f64>, usize), i32> {
    let n = y.len();
    if y.iter()
        .any(|v| !v.is_finite() || *v < 0. || v.fract() != 0.)
        || x.iter().any(|v| !v.is_finite())
        || x[..n].iter().any(|v| *v != 1.)
    {
        return Err(INVALID);
    }
    let has_zeros = y.contains(&0.);
    if has_zeros && k == 2 {
        // Profiling out the intercept equates the count-weighted predictor
        // mean to the model mean. A finite slope exists exactly when that
        // target lies strictly inside the predictor range. Check support
        // directly so rounding a weighted mean cannot hide an interior point.
        let predictor = &x[n..];
        let low = predictor.iter().copied().fold(f64::INFINITY, f64::min);
        let high = predictor.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let positive = || predictor.iter().zip(y).filter(|(_, count)| **count > 0.);
        if !positive().any(|(&v, _)| v > low) || !positive().any(|(&v, _)| v < high) {
            return Err(FINITE_MAXIMUM_UNCERTIFIED);
        }
    } else if has_zeros {
        // For higher dimensions, full positive-count rank is sufficient.

        let positive = y.iter().filter(|v| **v > 0.).count();
        if positive < k {
            return Err(FINITE_MAXIMUM_UNCERTIFIED);
        }
        let mut support: Vec<Vec<f64>> = x
            .chunks_exact(n)
            .map(|col| {
                col.iter()
                    .zip(y)
                    .filter_map(|(&a, &b)| (b > 0.).then_some(a))
                    .collect()
            })
            .collect();
        factor(&mut support, &mut []).map_err(|_| FINITE_MAXIMUM_UNCERTIFIED)?;
    }
    let mut beta = vec![0.; k];
    beta[0] = y.iter().map(|v| v / n as f64).sum::<f64>().ln();
    let mut design = vec![vec![0.; n]; k];
    let mut work = [vec![0.; n]];
    let mut mu = vec![0.; n];
    let mut delta = vec![0.; n];
    for iteration in 1..=100 {
        for i in 0..n {
            let eta: f64 = (0..k).map(|j| x[j * n + i] * beta[j]).sum();
            mu[i] = eta.exp();
            let root = mu[i].sqrt();
            if !root.is_finite() || root == 0. {
                return Err(NUMERICAL_ERROR);
            }
            work[0][i] = (y[i] - mu[i]) / root;
            for j in 0..k {
                design[j][i] = x[j * n + i] * root;
            }
        }
        let (order, scales) = factor(&mut design, &mut work)?;
        let step = solve(&design, &order, &scales, &mut work[0]);
        for (i, d) in delta.iter_mut().enumerate() {
            *d = (0..k).map(|j| x[j * n + i] * step[j]).sum();
        }
        if delta.iter().any(|d| !d.is_finite()) {
            return Err(NUMERICAL_ERROR);
        }
        let max_change = delta.iter().copied().map(f64::abs).fold(0., f64::max);
        // A full Newton step this close is more accurate than comparing two
        // nearly equal likelihoods. Always test the undamped predictor step.
        let mut scale = 1.;
        if max_change > 1e-8 {
            loop {
                let gain: f64 = (0..n)
                    .map(|i| {
                        let d = delta[i] * scale;
                        y[i] * d - mu[i] * d.exp_m1()
                    })
                    .sum();
                if gain.is_finite() && gain >= 0. {
                    break;
                }
                scale *= 0.5;
                if scale < f64::EPSILON {
                    return Err(NUMERICAL_ERROR);
                }
            }
        }
        for (b, s) in beta.iter_mut().zip(step) {
            *b += scale * s;
            if !b.is_finite() {
                return Err(NUMERICAL_ERROR);
            }
        }
        if max_change <= 1e-12 {
            if let Some(mut moments) = moments {
                // The last Newton update has already been applied. Reuse the
                // workspace for the information and scores at the returned beta.
                for i in 0..n {
                    let eta: f64 = (0..k).map(|j| x[j * n + i] * beta[j]).sum();
                    let mean = eta.exp();
                    let root = mean.sqrt();
                    if !mean.is_finite() || mean == 0. {
                        return Err(NUMERICAL_ERROR);
                    }
                    for j in 0..k {
                        let value = x[j * n + i];
                        design[j][i] = value * root;
                        if !design[j][i].is_finite() {
                            return Err(NUMERICAL_ERROR);
                        }
                    }
                    if let Some(scores) = moments.scores.as_deref_mut() {
                        for (j, value) in scores[i * k..(i + 1) * k].iter_mut().enumerate() {
                            *value = x[j * n + i] * (y[i] - mean);
                            if !value.is_finite() {
                                return Err(NUMERICAL_ERROR);
                            }
                        }
                    }
                }
                let (order, scales) = factor(&mut design, &mut [])?;
                inverse_bread(&design, &order, &scales, moments.inverse_bread);
                if !moments.inverse_bread.iter().all(|v| v.is_finite()) {
                    return Err(NUMERICAL_ERROR);
                }
            }
            return Ok((beta, iteration));
        }
    }
    Err(NUMERICAL_ERROR)
}

/// # Safety
/// All buffers must be valid and nonoverlapping. x holds k columns of n
/// doubles, beginning with an intercept. out and iterations hold k and 1 values.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_poisson(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    out: *mut f64,
    iterations: *mut usize,
) -> i32 {
    poisson(n, k, y, x, out, iterations, None)
}

/// # Safety
/// As for arboris_estimation_poisson; scores and bread must additionally
/// provide n*k and k*k writable, disjoint row-major doubles respectively.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_poisson_moments(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    out: *mut f64,
    iterations: *mut usize,
    scores: *mut f64,
    bread: *mut f64,
) -> i32 {
    if scores.is_null() || bread.is_null() {
        return INVALID;
    }
    poisson(n, k, y, x, out, iterations, Some((scores, bread)))
}

/// # Safety
/// As for the point fit; bread must hold k*k writable doubles disjoint from inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_estimation_poisson_information(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    out: *mut f64,
    iterations: *mut usize,
    bread: *mut f64,
) -> i32 {
    if bread.is_null() {
        return INVALID;
    }
    poisson(
        n,
        k,
        y,
        x,
        out,
        iterations,
        Some((std::ptr::null_mut(), bread)),
    )
}

unsafe fn poisson(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    out: *mut f64,
    iterations: *mut usize,
    outputs: Option<(*mut f64, *mut f64)>,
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
        || iterations.is_null()
    {
        return INVALID;
    }
    match std::panic::catch_unwind(|| {
        let moments = outputs.map(|(scores, bread)| Information {
            scores: (!scores.is_null()).then(|| slice::from_raw_parts_mut(scores, nx)),
            inverse_bread: slice::from_raw_parts_mut(bread, k * k),
        });
        fit(
            slice::from_raw_parts(y, n),
            slice::from_raw_parts(x, nx),
            k,
            moments,
        )
    }) {
        Ok(Ok((beta, it))) => {
            std::ptr::copy_nonoverlapping(beta.as_ptr(), out, k);
            *iterations = it;
            0
        }
        Ok(Err(code)) => code,
        Err(_) => NUMERICAL_ERROR,
    }
}

// Half the Poisson deviance contribution. The odd-power series for the log
// ratio avoids cancellation at nearly equal observed and fitted counts.
fn deviance_half(y: f64, mean: f64) -> f64 {
    if y == 0. {
        return mean;
    }
    let relative = (y - mean) / y;
    if relative.abs() < 0.25 {
        let v = relative / (1. + mean / y);
        let mut result = (y - mean) * v;
        let mut term = y * v;
        for j in 1..=32 {
            term *= v * v;
            let next = result + 2. * term / (2 * j + 1) as f64;
            if next == result {
                break;
            }
            result = next;
        }
        return result;
    }
    y * (y.ln() - mean.ln()) + (mean - y)
}

// log Pr(Y=y | mu=y). Stirling's correction after the 1/y^9 term has
// magnitude below 2e-16 for y >= 16, and avoids subtracting large factorials.
fn saturated_loglik(y: f64) -> f64 {
    if y == 0. {
        return 0.;
    }
    if y < 16. {
        return y * y.ln() - y - (2..=y as u32).map(|i| (i as f64).ln()).sum::<f64>();
    }
    let z = 1. / (y * y);
    let correction =
        (1. / 12. + z * (-1. / 360. + z * (1. / 1260. + z * (-1. / 1680. + z / 1188.)))) / y;
    -0.5 * ((2. * std::f64::consts::PI).ln() + y.ln()) - correction
}

/// # Safety
/// y and beta hold n and k values; x is column-major n by k. means holds n
/// and stats holds three writable doubles, disjoint from every other buffer.
#[no_mangle]
pub unsafe extern "C" fn arboris_poisson_fit_statistics(
    n: usize,
    k: usize,
    y: *const f64,
    x: *const f64,
    beta: *const f64,
    means: *mut f64,
    stats: *mut f64,
) -> i32 {
    let Some(nx) = n.checked_mul(k) else {
        return INVALID;
    };
    if k == 0
        || n < k
        || nx > isize::MAX as usize / 8
        || y.is_null()
        || x.is_null()
        || beta.is_null()
        || means.is_null()
        || stats.is_null()
    {
        return INVALID;
    }
    let y = slice::from_raw_parts(y, n);
    let x = slice::from_raw_parts(x, nx);
    let beta = slice::from_raw_parts(beta, k);
    let means = slice::from_raw_parts_mut(means, n);
    let null_mean = y.iter().map(|v| v / n as f64).sum::<f64>();
    let (mut ll, mut null_ll, mut deviance) = (0., 0., 0.);
    for (i, &count) in y.iter().enumerate() {
        let mean = (0..k).map(|j| x[j * n + i] * beta[j]).sum::<f64>().exp();
        if !count.is_finite()
            || count < 0.
            || count.fract() != 0.
            || !mean.is_finite()
            || mean == 0.
            || null_mean <= 0.
        {
            return NUMERICAL_ERROR;
        }
        means[i] = mean;
        let sat = saturated_loglik(count);
        let d = deviance_half(count, mean);
        ll += sat - d;
        null_ll += sat - deviance_half(count, null_mean);
        deviance += 2. * d;
    }
    let result = [ll, null_ll, deviance];
    if !result.iter().all(|v| v.is_finite()) {
        return NUMERICAL_ERROR;
    }
    slice::from_raw_parts_mut(stats, 3).copy_from_slice(&result);
    0
}

#[cfg(test)]
mod tests {
    use super::{deviance_half, saturated_loglik};

    #[test]
    fn poisson_loglik_large_nearly_equal_counts_matches_r() {
        // R: dpois(1e12, 1e12+1, log=TRUE); dpois(16,16,log=TRUE).
        let d = deviance_half(1e12, 1e12 + 1.);
        assert!((d / 5e-13 - 1.).abs() < 1e-12);
        assert!((saturated_loglik(1e12) - d + 14.73444909116953).abs() < 1e-13);
        assert!((saturated_loglik(16.) + 2.3104405502441732).abs() < 1e-14);
    }
}
