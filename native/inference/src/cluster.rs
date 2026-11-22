//! Identity-target CR2/CR3 in thin QR coordinates. No observation-by-observation matrix.
use super::{checked_count, outer, CLUSTERS, INVALID, NONFINITE};
use std::{collections::BTreeMap, slice};

const ADJUSTMENT: i32 = 6;
const BASIS: i32 = 7;
const EFFECTIVE_COUNT: i32 = 8;

fn dot(x: &[f64], y: &[f64]) -> f64 {
    x.iter().zip(y).map(|(a, b)| a * b).sum()
}
fn product(a: &[f64], x: &[f64]) -> Vec<f64> {
    a.chunks_exact(x.len()).map(|row| dot(row, x)).collect()
}

// Cyclic Jacobi diagonalization of I-Q_g'Q_g. Its eigenvalues must be positive.
fn adjustment(mut matrix: Vec<f64>, k: usize, power: i32, tolerance: f64) -> Result<Vec<f64>, i32> {
    let mut vectors = vec![0.; k * k];
    for i in 0..k {
        vectors[i * k + i] = 1.;
    }
    for _ in 0..64 {
        let mut rotated = false;
        for p in 0..k {
            for q in p + 1..k {
                let off = matrix[p * k + q];
                if off.abs() <= f64::EPSILON {
                    continue;
                }
                rotated = true;
                let a = matrix[p * k + p];
                let b = matrix[q * k + q];
                let delta = (b - a) / (2. * off);
                let tangent = delta.signum() / (delta.abs() + delta.hypot(1.));
                let c = 1. / tangent.hypot(1.);
                let s = tangent * c;
                for j in 0..k {
                    if j != p && j != q {
                        let x = matrix[j * k + p];
                        let y = matrix[j * k + q];
                        matrix[j * k + p] = c * x - s * y;
                        matrix[p * k + j] = matrix[j * k + p];
                        matrix[j * k + q] = s * x + c * y;
                        matrix[q * k + j] = matrix[j * k + q];
                    }
                    let x = vectors[j * k + p];
                    let y = vectors[j * k + q];
                    vectors[j * k + p] = c * x - s * y;
                    vectors[j * k + q] = s * x + c * y;
                }
                matrix[p * k + p] = a - tangent * off;
                matrix[q * k + q] = b + tangent * off;
                matrix[p * k + q] = 0.;
                matrix[q * k + p] = 0.;
            }
        }
        if !rotated {
            let mut result = vec![0.; k * k];
            for l in 0..k {
                let eigenvalue = matrix[l * k + l];
                if !eigenvalue.is_finite() || eigenvalue <= tolerance {
                    return Err(ADJUSTMENT);
                }
                let divisor = if power == 2 {
                    eigenvalue.sqrt()
                } else {
                    eigenvalue
                };
                for i in 0..k {
                    for j in 0..k {
                        result[i * k + j] += vectors[i * k + l] * vectors[j * k + l] / divisor;
                    }
                }
            }
            return Ok(result);
        }
    }
    Err(ADJUSTMENT)
}

struct DfMoment {
    trace: f64,
    diagonal: f64,
    cross: Vec<f64>,
}

impl DfMoment {
    fn add(&mut self, base: f64, loading: &[f64]) {
        let norm = dot(loading, loading);
        self.trace += base - norm;
        self.diagonal += base * (base - 2. * norm);
        outer(&mut self.cross, loading, loading, 1.);
    }
    fn degrees(&self) -> Result<f64, i32> {
        let denominator = self.diagonal + dot(&self.cross, &self.cross);
        let df = self.trace * self.trace / denominator;
        if self.trace > 0. && denominator > 0. && df.is_finite() {
            Ok(df)
        } else {
            Err(ADJUSTMENT)
        }
    }
}

/// # Safety
/// Inputs q, map, e and ids are aligned arrays of lengths n*k, contrasts*k, n and n.
/// Writable outputs covariance and dfs have contrasts^2 and contrasts elements.
/// All outputs are disjoint from each other and from all inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_cluster_qr(
    n: usize,
    k: usize,
    contrasts: usize,
    method: i32,
    q: *const f64,
    map: *const f64,
    e: *const f64,
    ids: *const i64,
    covariance: *mut f64,
    dfs: *mut f64,
) -> i32 {
    arboris_inference_cluster_qr_diagnostics(
        n,
        k,
        contrasts,
        method,
        q,
        map,
        e,
        ids,
        covariance,
        dfs,
        std::ptr::null_mut(),
        std::ptr::null_mut(),
    )
}

/// # Safety
/// Same aligned, disjoint buffers as arboris_inference_cluster_qr. For optional
/// diagnostics, provide both a writable array of contrasts doubles and one usize.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_cluster_qr_diagnostics(
    n: usize,
    k: usize,
    contrasts: usize,
    method: i32,
    q: *const f64,
    map: *const f64,
    e: *const f64,
    ids: *const i64,
    covariance: *mut f64,
    dfs: *mut f64,
    effective_counts: *mut f64,
    cluster_count: *mut usize,
) -> i32 {
    arboris_inference_cluster_qr_summary(
        n,
        k,
        contrasts,
        method,
        q,
        map,
        e,
        ids,
        covariance,
        dfs,
        effective_counts,
        cluster_count,
        std::ptr::null_mut(),
    )
}

#[repr(C)]
pub struct ClusterSizes {
    minimum: usize,
    maximum: usize,
    bins: [usize; usize::BITS as usize],
}

/// # Safety
/// Same buffers as arboris_inference_cluster_qr_diagnostics. If non-null, sizes must
/// point to a disjoint writable ClusterSizes. Bin j covers [2^j, 2^(j+1)-1] rows.
#[no_mangle]
pub unsafe extern "C" fn arboris_inference_cluster_qr_summary(
    n: usize,
    k: usize,
    contrasts: usize,
    method: i32,
    q: *const f64,
    map: *const f64,
    e: *const f64,
    ids: *const i64,
    covariance: *mut f64,
    dfs: *mut f64,
    effective_counts: *mut f64,
    cluster_count: *mut usize,
    sizes: *mut ClusterSizes,
) -> i32 {
    if n <= k
        || k == 0
        || contrasts == 0
        || ![2, 3].contains(&method)
        || q.is_null()
        || map.is_null()
        || e.is_null()
        || ids.is_null()
        || covariance.is_null()
        || effective_counts.is_null() != cluster_count.is_null()
        || (method == 2 && dfs.is_null())
    {
        return INVALID;
    }
    let (Ok(nk), Ok(kk), Ok(ck), Ok(cc)) = (
        checked_count(n, k),
        checked_count(k, k),
        checked_count(contrasts, k),
        checked_count(contrasts, contrasts),
    ) else {
        return INVALID;
    };
    let q = slice::from_raw_parts(q, nk);
    let map = slice::from_raw_parts(map, ck);
    let e = slice::from_raw_parts(e, n);
    if !q.iter().chain(map).chain(e).all(|x| x.is_finite()) {
        return INVALID;
    }
    let mut groups = BTreeMap::<i64, Vec<usize>>::new();
    for (i, id) in slice::from_raw_parts(ids, n).iter().enumerate() {
        groups.entry(*id).or_default().push(i);
    }
    if groups.len() < 2 {
        return CLUSTERS;
    }
    let mut total = vec![0.; kk];
    let mut covariance_result = vec![0.; cc];
    let mut moments: Vec<_> = (0..if method == 2 { contrasts } else { 0 })
        .map(|_| DfMoment {
            trace: 0.,
            diagonal: 0.,
            cross: vec![0.; kk],
        })
        .collect();
    // Under the identity target gamma_g is the squared norm of Q_g (c R^-1)'.
    // Rescale each contrast once to preserve scale invariance for very small loadings.
    let mut effective = Vec::new();
    if !effective_counts.is_null() {
        for contrast in map.chunks_exact(k) {
            let scale = contrast
                .iter()
                .fold(0_f64, |largest, x| largest.max(x.abs()));
            if scale == 0. {
                return EFFECTIVE_COUNT;
            }
            let direction: Vec<_> = contrast.iter().map(|x| x / scale).collect();
            effective.push((direction, 0., 0.));
        }
    }
    let tolerance = (n as f64) * f64::EPSILON;
    for rows in groups.values() {
        let mut gram = vec![0.; kk];
        let mut score = vec![0.; k];
        for &i in rows {
            let row = &q[i * k..(i + 1) * k];
            outer(&mut gram, row, row, 1.);
            for j in 0..k {
                score[j] += row[j] * e[i];
            }
        }
        for (direction, sum, sum_squares) in &mut effective {
            let gamma: f64 = rows
                .iter()
                .map(|&i| dot(&q[i * k..(i + 1) * k], direction).powi(2))
                .sum();
            *sum += gamma;
            *sum_squares += gamma * gamma;
        }
        let mut complement = vec![0.; kk];
        for i in 0..kk {
            total[i] += gram[i];
            complement[i] = if i % (k + 1) == 0 { 1. } else { 0. } - gram[i];
        }
        let correction = match adjustment(complement, k, method, tolerance) {
            Ok(a) => a,
            Err(code) => return code,
        };
        let adjusted = product(map, &product(&correction, &score));
        outer(&mut covariance_result, &adjusted, &adjusted, 1.);
        for (contrast, moment) in map.chunks_exact(k).zip(&mut moments) {
            // The Satterthwaite ratio is homogeneous of degree zero in the contrast.
            let scale = contrast
                .iter()
                .fold(0_f64, |largest, x| largest.max(x.abs()));
            if scale == 0. {
                return ADJUSTMENT;
            }
            let normalized: Vec<_> = contrast.iter().map(|x| x / scale).collect();
            let d = product(&correction, &normalized);
            let loading = product(&gram, &d);
            moment.add(dot(&d, &loading), &loading);
        }
    }
    for (i, entry) in total.iter().enumerate() {
        let expected = if i % (k + 1) == 0 { 1. } else { 0. };
        if !entry.is_finite() || (entry - expected).abs() > 8. * tolerance {
            return BASIS;
        }
    }
    if !covariance_result.iter().all(|x| x.is_finite()) {
        return NONFINITE;
    }
    let degrees = match moments
        .iter()
        .map(DfMoment::degrees)
        .collect::<Result<Vec<_>, _>>()
    {
        Ok(values) => values,
        Err(code) => return code,
    };
    for (j, (_, sum, sum_squares)) in effective.iter().enumerate() {
        let count = sum * sum / sum_squares;
        if !count.is_finite() || *sum_squares <= 0. {
            return EFFECTIVE_COUNT;
        }
        effective_counts.add(j).write(count);
    }
    if !cluster_count.is_null() {
        cluster_count.write(groups.len());
    }
    if !sizes.is_null() {
        let mut summary = ClusterSizes {
            minimum: n,
            maximum: 0,
            bins: [0; usize::BITS as usize],
        };
        for rows in groups.values() {
            let size = rows.len();
            summary.minimum = summary.minimum.min(size);
            summary.maximum = summary.maximum.max(size);
            summary.bins[size.ilog2() as usize] += 1;
        }
        sizes.write(summary);
    }
    std::ptr::copy_nonoverlapping(covariance_result.as_ptr(), covariance, cc);
    if method == 2 {
        std::ptr::copy_nonoverlapping(degrees.as_ptr(), dfs, contrasts);
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unbalanced_ols_against_clubsandwich() {
        let x: Vec<_> = (1..=17).map(|i| ((7 * i) % 13 - 6) as f64).collect();
        let y: Vec<_> = (1..=17)
            .map(|i| ((3 * i * i + 2 * i) % 19 - 8) as f64)
            .collect();
        let mean = x.iter().sum::<f64>() / 17.;
        let scale = x.iter().map(|v| (v - mean).powi(2)).sum::<f64>().sqrt();
        let int = 1. / 17_f64.sqrt();
        let q: Vec<_> = x.iter().flat_map(|v| [int, (v - mean) / scale]).collect();
        let map = [int, -mean / scale, 0., 1. / scale];
        let mut qty = [0., 0.];
        for (row, y) in q.chunks_exact(2).zip(&y) {
            for j in 0..2 {
                qty[j] += row[j] * y;
            }
        }
        let e: Vec<_> = q
            .chunks_exact(2)
            .zip(&y)
            .map(|(row, y)| y - dot(row, &qty))
            .collect();
        let ids: Vec<i64> = [2, 4, 3, 5, 3]
            .into_iter()
            .enumerate()
            .flat_map(|(i, n)| std::iter::repeat_n(i as i64, n))
            .collect();
        for (method, wanted) in [
            (
                2,
                [
                    3.4722587361990214,
                    -0.14965726918080094,
                    0.062409410710455138,
                ],
            ),
            (
                3,
                [
                    4.6408765526148859,
                    -0.17769344138879825,
                    0.086019162702742555,
                ],
            ),
        ] {
            let mut cov = [0.; 4];
            let mut df = [0.; 2];
            let status = unsafe {
                arboris_inference_cluster_qr(
                    17,
                    2,
                    2,
                    method,
                    q.as_ptr(),
                    map.as_ptr(),
                    e.as_ptr(),
                    ids.as_ptr(),
                    cov.as_mut_ptr(),
                    df.as_mut_ptr(),
                )
            };
            assert_eq!(status, 0);
            for (a, b) in [cov[0], cov[1], cov[3]].into_iter().zip(wanted) {
                assert!((a / b - 1.).abs() < 1e-12);
            }
            if method == 2 {
                for (a, b) in df.into_iter().zip([3.5113115717711469, 3.3981821262742615]) {
                    assert!((a / b - 1.).abs() < 1e-12);
                }
            }
        }
    }

    #[test]
    fn singular_complement_is_a_method_refusal() {
        assert_eq!(
            adjustment(vec![1., 0., 0., 0.], 2, 2, 1e-14),
            Err(ADJUSTMENT)
        );
    }
}
