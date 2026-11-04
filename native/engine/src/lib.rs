//! arboris-engine as a library: the command-line program and the in-process C ABI share these fits.
//! A panic becomes a nonzero status, never an unwind into C.
pub mod csv;
pub mod dist;
pub mod iv;
pub mod linalg;
pub mod models;

use std::panic::catch_unwind;
use std::slice;

pub const ABI_VERSION: i32 = 1;
pub const STATUS_OK: i32 = 0;
pub const STATUS_PANIC: i32 = 1;
/// The requested dimensions are outside the fitted diagnostics' domain.
pub const STATUS_NOT_IDENTIFIED: i32 = 2;
pub const STATUS_BAD_ARGUMENTS: i32 = 3;
/// A computation failed after input admission; never an unsupported-feature fallback.
pub const STATUS_NUMERICAL_ERROR: i32 = 4;

#[no_mangle]
pub extern "C" fn arboris_engine_abi() -> i32 { ABI_VERSION }

/// Doubles `arboris_iv_2sls` writes for k = n_exog + n_endog parameters.
#[no_mangle]
pub extern "C" fn arboris_iv_2sls_output_len(n_exog: usize, n_endog: usize) -> usize {
    let k = n_exog + n_endog;
    k + k * k + 2 + n_endog + 5
}

unsafe fn columns<'a>(pointers: *const *const f64, count: usize, rows: usize) -> Vec<&'a [f64]> {
    if count == 0 { return Vec::new(); }
    slice::from_raw_parts(pointers, count).iter().map(|pointer| slice::from_raw_parts(*pointer, rows)).collect()
}

/// Output, in order: params[k], cov[k*k] row-major, ssr, centered tss, first-stage Wald[n_endog],
/// first-stage residual df, Wooldridge regression, Wooldridge overid, Sargan, Wu-Hausman (NaN when not computed).
///
/// # Safety
/// Every column pointer must address `rows` doubles and `out` must address `out_len` doubles.
#[no_mangle]
pub unsafe extern "C" fn arboris_iv_2sls(
    rows: usize, y: *const f64,
    exog: *const *const f64, n_exog: usize,
    endog: *const *const f64, n_endog: usize,
    instruments: *const *const f64, n_instruments: usize,
    covariance: i32, threads: usize, out: *mut f64, out_len: usize,
) -> i32 {
    if out_len != arboris_iv_2sls_output_len(n_exog, n_endog) || y.is_null() || out.is_null() { return STATUS_BAD_ARGUMENTS; }
    let kind = match covariance { 0 => iv::Covariance::Unadjusted, 1 => iv::Covariance::Robust, _ => return STATUS_BAD_ARGUMENTS };
    if n_endog == 0 || n_instruments < n_endog || rows <= n_exog + 2 * n_endog {
        return STATUS_NOT_IDENTIFIED;
    }
    let input = iv::IvInput {
        y: slice::from_raw_parts(y, rows),
        exog: columns(exog, n_exog, rows),
        endog: columns(endog, n_endog, rows),
        instruments: columns(instruments, n_instruments, rows),
        covariance: kind,
        threads: threads.max(1),
    };
    let out = slice::from_raw_parts_mut(out, out_len);
    match catch_unwind(|| iv::iv_2sls(&input)) {
        Err(_) => STATUS_PANIC,
        Ok(Err(_)) => STATUS_NUMERICAL_ERROR,
        Ok(Ok(fit)) => {
            let mut values = fit.params.clone();
            for row in &fit.cov { values.extend_from_slice(row); }
            values.extend([fit.ssr, fit.centered_tss]);
            values.extend_from_slice(&fit.first_stage_wald);
            values.extend([fit.first_stage_df_resid, fit.wooldridge_regression, fit.wooldridge_overid, fit.sargan, fit.wu_hausman]);
            out.copy_from_slice(&values);
            STATUS_OK
        }
    }
}
