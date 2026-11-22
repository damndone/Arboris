//! Pearson independence statistic, with Yates's correction for one degree of freedom.
use std::slice;

/// # Safety
/// counts points to rows * cols aligned u64 counts; out points to one writable f64.
#[no_mangle]
pub unsafe extern "C" fn arboris_chi_square(
    counts: *const u64,
    rows: usize,
    cols: usize,
    out: *mut f64,
) -> i32 {
    let Some(cells) = rows.checked_mul(cols) else {
        return 1;
    };
    if counts.is_null()
        || out.is_null()
        || rows < 2
        || cols < 2
        || cells > isize::MAX as usize / size_of::<u64>()
    {
        return 1;
    }
    let table = slice::from_raw_parts(counts, cells);
    let mut row_sums = vec![0_u64; rows];
    let mut col_sums = vec![0_u64; cols];
    let mut total = 0_u64;
    for (r, row) in table.chunks_exact(cols).enumerate() {
        for (c, &n) in row.iter().enumerate() {
            if n > (1_u64 << 53) - total {
                return 1;
            }
            total += n;
            row_sums[r] += n;
            col_sums[c] += n;
        }
    }
    if row_sums.contains(&0) || col_sums.contains(&0) {
        return 2;
    }
    let total = u128::from(total);
    let corrected = rows == 2 && cols == 2;
    let mut statistic = 0.;
    for (r, row) in table.chunks_exact(cols).enumerate() {
        for (c, &n) in row.iter().enumerate() {
            let marginal_product = u128::from(row_sums[r]) * u128::from(col_sums[c]);
            // Take the exact difference before converting nearly equal large counts to float.
            let diff = (u128::from(n) * total).abs_diff(marginal_product);
            let deviation = if corrected {
                (2 * diff).saturating_sub(total) as f64 / 2.
            } else {
                diff as f64
            };
            statistic += deviation * deviation / (total as f64 * marginal_product as f64);
        }
    }
    *out = statistic;
    0
}
