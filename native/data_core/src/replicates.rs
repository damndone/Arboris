//! Balanced half-sample weights in Sylvester row order.
use std::slice;

/// # Safety
/// Inputs address rows aligned weights and signed, one-based stratum codes.
/// Output addresses rows writable f64s disjoint from the inputs.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_sylvester_weights(
    base: *const f64,
    codes: *const isize,
    rows: usize,
    replicate: usize,
    output: *mut f64,
) -> i32 {
    if base.is_null()
        || codes.is_null()
        || output.is_null()
        || !base.is_aligned()
        || !codes.is_aligned()
        || !output.is_aligned()
        || rows > isize::MAX as usize / 8
    {
        return -1;
    }
    let base = slice::from_raw_parts(base, rows);
    let codes = slice::from_raw_parts(codes, rows);
    let output = slice::from_raw_parts_mut(output, rows);
    for ((slot, &weight), &code) in output.iter_mut().zip(base).zip(codes) {
        let second = (replicate & code.unsigned_abs()).count_ones() & 1 != 0;
        *slot = if second == (code < 0) {
            weight * 2.0
        } else {
            0.0
        };
    }
    0
}
