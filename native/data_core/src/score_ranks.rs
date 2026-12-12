use std::slice;

/// Return twice the positive rank sum and write (true positives, false positives)
/// at each descending inclusive threshold. Equal scores receive average ranks.
///
/// # Safety
/// Scores and positive flags address rows elements. Thresholds and disjoint
/// writable output address count doubles and count pairs respectively.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_score_ranks(
    scores: *const f64,
    positive: *const u8,
    rows: usize,
    thresholds: *const f64,
    count: usize,
    output: *mut [u64; 2],
) -> i64 {
    if scores.is_null()
        || !scores.is_aligned()
        || positive.is_null()
        || rows > u32::MAX as usize
        || rows > isize::MAX as usize / 8
        || thresholds.is_null()
        || !thresholds.is_aligned()
        || count > isize::MAX as usize / 16
        || output.is_null()
        || !output.is_aligned()
    {
        return -1;
    }
    let scores = slice::from_raw_parts(scores, rows);
    let positive = slice::from_raw_parts(positive, rows);
    let thresholds = slice::from_raw_parts(thresholds, count);
    if scores.iter().chain(thresholds).any(|s| !s.is_finite()) {
        return -2;
    }
    if thresholds.windows(2).any(|pair| pair[0] < pair[1])
        || (rows as u64) * (rows as u64 + 1) > 1 << 53
    {
        return -1;
    }
    let output = slice::from_raw_parts_mut(output, count);
    let mut order: Vec<_> = (0..rows as u32).collect();
    order.sort_unstable_by(|&a, &b| scores[b as usize].total_cmp(&scores[a as usize]));
    let (mut start, mut next, mut hits, mut doubled) = (0, 0, 0, 0);
    while start < rows {
        let score = scores[order[start] as usize];
        while next < count && thresholds[next] > score {
            output[next] = [hits, start as u64 - hits];
            next += 1;
        }
        let mut end = start;
        let before = hits;
        while end < rows && scores[order[end] as usize] == score {
            hits += u64::from(positive[order[end] as usize] != 0);
            end += 1;
        }
        doubled += (hits - before) * (2 * rows + 1 - start - end) as u64;
        start = end;
    }
    output[next..].fill([hits, rows as u64 - hits]);
    doubled as i64
}
