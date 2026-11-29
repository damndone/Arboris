//! Sum paired probability differences and their coefficient gradients.
use super::{INVALID, NUMERICAL_ERROR};
use std::slice;

fn logistic(eta: f64) -> (f64, f64) {
    let tail = (-eta.abs()).exp();
    let small = tail / (1.0 + tail);
    let large = 1.0 / (1.0 + tail);
    if eta >= 0.0 {
        (large, small)
    } else {
        (small, large)
    }
}

/// # Safety
/// before and after each contain n*k row-major doubles, beta contains k,
/// and out contains k+1 writable doubles disjoint from all inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_logit_paired_change(
    n: usize,
    k: usize,
    before: *const f64,
    after: *const f64,
    beta: *const f64,
    out: *mut f64,
) -> i32 {
    let Some(size) = n.checked_mul(k) else {
        return INVALID;
    };
    if n == 0
        || k == 0
        || size >= isize::MAX as usize / 8
        || before.is_null()
        || after.is_null()
        || beta.is_null()
        || out.is_null()
    {
        return INVALID;
    }
    let beta = slice::from_raw_parts(beta, k);
    let sums = slice::from_raw_parts_mut(out, k + 1);
    sums.fill(0.0);
    let x = slice::from_raw_parts(before, size);
    let z = slice::from_raw_parts(after, size);
    for (a, b) in x.chunks_exact(k).zip(z.chunks_exact(k)) {
        let dot = |v: &[f64]| v.iter().zip(beta).map(|(j, t)| j * t).sum::<f64>();
        let e0 = dot(a);
        let e1 = dot(b);
        if !e0.is_finite() || !e1.is_finite() {
            return NUMERICAL_ERROR;
        }
        let (p0, q0) = logistic(e0);
        let (p1, q1) = logistic(e1);
        // expm1 preserves small differences and either tail near saturation.
        sums[0] += if e1 >= e0 {
            p1 * q0 * -(e0 - e1).exp_m1()
        } else {
            p0 * q1 * (e1 - e0).exp_m1()
        };
        for j in 0..k {
            sums[j + 1] += (p1 * q1) * b[j] - (p0 * q0) * a[j];
        }
    }
    if sums.iter().all(|v| v.is_finite()) {
        0
    } else {
        NUMERICAL_ERROR
    }
}

#[cfg(test)]
mod tests {
    use super::arboris_logit_paired_change;

    #[test]
    fn positive_saturated_tail_keeps_effect_and_gradient() {
        let mut block = [0.0; 2];
        let status = unsafe {
            arboris_logit_paired_change(
                1,
                1,
                [40.0].as_ptr(),
                [41.0].as_ptr(),
                [1.0].as_ptr(),
                block.as_mut_ptr(),
            )
        };
        assert_eq!(status, 0);
        // R: plogis(40, lower.tail=FALSE)-plogis(41, lower.tail=FALSE)
        assert!((block[0] / 2.6854720659566001e-18 - 1.0).abs() < 1e-14);
        // R: 41*dlogis(41)-40*dlogis(40)
        assert!((block[1] / -1.0585600044892902e-16 - 1.0).abs() < 1e-14);
    }
}
