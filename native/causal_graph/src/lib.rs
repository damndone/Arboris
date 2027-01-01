//! PC-stable over discrete codes in the order of pcalg 2.7: skeleton method "stable", G-square tests with the
//! n < 10 df rule of `gSquareDis`, the conservative collider check of `pc.cons.intern` (version.unf = 2, 1) and
//! the conflict-marking orientation of `udag2pdagRelaxed` (solve.confl = TRUE). Every loop visits pairs in the
//! order R's `which(arr.ind = TRUE)` returns them, so separating sets and orientations match pcalg's.
use std::collections::BTreeSet;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::slice;

mod ordering;
#[path = "../../shared/partials.rs"]
mod partials;

const OK: i32 = 0;
const INVALID: i32 = 1;
const MISSING_CRITICAL: i32 = 2;
const NEIGHBOURHOOD_TOO_LARGE: i32 = 3;
const AMBIGUOUS_ORDER: i32 = 4;

#[no_mangle]
pub extern "C" fn arboris_causal_graph_abi() -> i32 {
    4
}

/// Transitive closure over nonempty paths. Only cycles make a vertex reach itself.
///
/// # Safety
/// The caller exclusively owns the square row-major byte matrix for the duration of the call.
#[no_mangle]
pub unsafe extern "C" fn arboris_reachable(edges: *mut u8, width: usize) -> i32 {
    let mut masks = [0_u128; u128::BITS as usize];
    if edges.is_null() || width == 0 || width > masks.len() {
        return INVALID;
    }
    let rows = &mut masks[..width];
    let cells = slice::from_raw_parts_mut(edges, width * width);
    for (mask, row) in rows.iter_mut().zip(cells.chunks_exact(width)) {
        for (j, &present) in row.iter().enumerate() {
            *mask |= u128::from(present != 0) << j;
        }
    }
    close_paths(rows);
    for (&mask, row) in rows.iter().zip(cells.chunks_exact_mut(width)) {
        for (j, present) in row.iter_mut().enumerate() {
            *present = ((mask >> j) & 1) as u8;
        }
    }
    OK
}

fn close_paths(rows: &mut [u128]) {
    for k in 0..rows.len() {
        let via = rows[k];
        for mask in rows.iter_mut() {
            if *mask & (1 << k) != 0 {
                *mask |= via;
            }
        }
    }
}

/// Counts [forward, reverse, undirected, conflict, absent] edges and
/// [forward, reverse, disconnected, unidentified] relations for each ordered pair.
///
/// # Safety
/// Supply batch * width² row-major bytes, pair_count index pairs and a disjoint
/// writable buffer of pair_count * 9 counters, all aligned and valid throughout.
#[no_mangle]
pub unsafe extern "C" fn arboris_graph_votes(
    graphs: *const i8,
    batch: usize,
    width: usize,
    pairs: *const usize,
    pair_count: usize,
    out: *mut u64,
) -> i32 {
    if graphs.is_null()
        || pairs.is_null()
        || out.is_null()
        || !(2..=128).contains(&width)
        || !(1..=1000).contains(&batch)
        || !(1..=width * (width - 1)).contains(&pair_count)
    {
        return INVALID;
    }
    let pairs = slice::from_raw_parts(pairs, 2 * pair_count);
    if pairs
        .chunks_exact(2)
        .any(|p| p[0] >= width || p[1] >= width || p[0] == p[1])
    {
        return INVALID;
    }
    let votes = slice::from_raw_parts_mut(out, 9 * pair_count);
    votes.fill(0);
    let size = width * width;
    for graph in slice::from_raw_parts(graphs, size * batch).chunks_exact(size) {
        let mut definite = [0_u128; 128];
        let mut possible = [0_u128; 128];
        for (i, row) in graph.chunks_exact(width).enumerate() {
            for (j, &value) in row.iter().enumerate() {
                if value == 0 {
                    continue;
                }
                if i == j {
                    return INVALID;
                }
                match (value, graph[j * width + i]) {
                    (1, 0) => definite[i] |= 1 << j,
                    (1, 1) | (2, 2) => {}
                    _ => return INVALID,
                }
                possible[i] |= 1 << j;
            }
        }
        let ambiguous = possible != definite;
        close_paths(&mut definite[..width]);
        if ambiguous {
            close_paths(&mut possible[..width]);
        }
        for (pair, counts) in pairs.chunks_exact(2).zip(votes.chunks_exact_mut(9)) {
            let (a, b) = (pair[0], pair[1]);
            let edge = match (graph[a * width + b], graph[b * width + a]) {
                (1, 0) => 0,
                (0, 1) => 1,
                (1, 1) => 2,
                (2, 2) => 3,
                _ => 4,
            };
            let forward = definite[a] & (1 << b) != 0;
            let reverse = definite[b] & (1 << a) != 0;
            let relation = match (forward, reverse) {
                (true, false) => 5,
                (false, true) => 6,
                (false, false)
                    if !ambiguous
                        || (possible[a] & (1 << b) == 0 && possible[b] & (1 << a) == 0) =>
                {
                    7
                }
                _ => 8,
            };
            counts[edge] += 1;
            counts[relation] += 1;
        }
    }
    OK
}

/// Each column may be unused, conditioned on, or one of the two tested variables.
/// Returns the required number of slots, writing only when the buffer is large enough.
///
/// # Safety
/// Supply cols aligned level counts and a disjoint, writable array of capacity u64s.
#[no_mangle]
pub unsafe extern "C" fn arboris_pc_degrees(
    levels: *const u32,
    cols: usize,
    rows: usize,
    output: *mut u64,
    capacity: usize,
) -> isize {
    if levels.is_null()
        || output.is_null()
        || cols < 2
        || rows == 0
        || cols > isize::MAX as usize / 4
    {
        return -1;
    }
    let bound = (rows / 10) as u64;
    let mut products = [BTreeSet::from([1_u64]), BTreeSet::new(), BTreeSet::new()];
    for &level in slice::from_raw_parts(levels, cols) {
        if !(2..=256).contains(&level) {
            return -1;
        }
        let levels = u64::from(level);
        let mut next = products.clone();
        for (tested, values) in products.iter().enumerate() {
            for &value in values {
                if value <= bound / levels {
                    next[tested].insert(value * levels);
                }
                if tested < 2 && value <= bound / (levels - 1) {
                    next[tested + 1].insert(value * (levels - 1));
                }
            }
        }
        products = next;
    }
    let [_, _, degrees] = products;
    let needed = degrees.len();
    if needed <= capacity {
        for (slot, df) in slice::from_raw_parts_mut(output, needed)
            .iter_mut()
            .zip(degrees)
        {
            *slot = df;
        }
    }
    needed as isize
}

struct Tests<'a> {
    codes: &'a [u8],
    rows: usize,
    levels: &'a [u32],
    df_values: &'a [u64],
    critical: &'a [f64],
    counts: Vec<u64>,
    performed: u64,
    below_min_rows: u64,
}

impl Tests<'_> {
    fn degrees_of_freedom(&self, x: usize, y: usize, given: &[usize]) -> Option<u64> {
        let mut df = u64::from(self.levels[x] - 1).checked_mul(u64::from(self.levels[y] - 1))?;
        for &s in given {
            df = df.checked_mul(u64::from(self.levels[s]))?;
        }
        Some(df)
    }

    /// Whether x and y are independent given the set: p >= alpha, decided as G-square <= the critical value.
    fn independent(&mut self, x: usize, y: usize, given: &[usize]) -> Result<bool, i32> {
        self.performed += 1;
        let rows = self.rows as u64;
        let df = match self.degrees_of_freedom(x, y, given) {
            Some(df) if df.checked_mul(10).is_some_and(|bound| rows >= bound) => df,
            _ => {
                self.below_min_rows += 1;
                return Ok(true);
            }
        };
        let critical = match self.df_values.binary_search(&df) {
            Ok(index) => self.critical[index],
            Err(_) => return Err(MISSING_CRITICAL),
        };
        Ok(self.g_square(x, y, given) <= critical)
    }

    fn g_square(&mut self, x: usize, y: usize, given: &[usize]) -> f64 {
        let (lx, ly) = (self.levels[x] as usize, self.levels[y] as usize);
        let configurations: usize = given.iter().map(|&s| self.levels[s] as usize).product();
        self.counts.clear();
        self.counts.resize(lx * ly * configurations, 0);
        let (codes, rows) = (self.codes, self.rows);
        let column = |index: usize| &codes[index * rows..(index + 1) * rows];
        let (xs, ys) = (column(x), column(y));
        let columns: Vec<&[u8]> = given.iter().map(|&s| column(s)).collect();
        for row in 0..self.rows {
            let mut z = 0usize;
            for (column, &s) in columns.iter().zip(given) {
                z = z * self.levels[s] as usize + column[row] as usize;
            }
            self.counts[(z * ly + ys[row] as usize) * lx + xs[row] as usize] += 1;
        }
        let mut statistic = 0.0f64;
        let mut row_totals = vec![0u64; lx];
        let mut column_totals = vec![0u64; ly];
        for z in 0..configurations {
            let cells = &self.counts[z * lx * ly..(z + 1) * lx * ly];
            row_totals.iter_mut().for_each(|total| *total = 0);
            column_totals.iter_mut().for_each(|total| *total = 0);
            let mut total = 0u64;
            for j in 0..ly {
                for i in 0..lx {
                    let count = cells[j * lx + i];
                    row_totals[i] += count;
                    column_totals[j] += count;
                    total += count;
                }
            }
            for j in 0..ly {
                for i in 0..lx {
                    let count = cells[j * lx + i];
                    if count > 0 {
                        let observed = count as f64;
                        let ratio = total as f64 / (row_totals[i] as f64 * column_totals[j] as f64);
                        statistic += 2.0 * observed * (observed * ratio).ln();
                    }
                }
            }
        }
        statistic
    }
}

fn next_subset(chosen: &mut [usize], size: usize) -> bool {
    let k = chosen.len();
    let mut index = k;
    while index > 0 {
        index -= 1;
        if chosen[index] < size - k + index {
            chosen[index] += 1;
            for later in index + 1..k {
                chosen[later] = chosen[later - 1] + 1;
            }
            return true;
        }
    }
    false
}

struct Skeleton {
    adjacent: Vec<bool>,
    sepsets: Vec<Option<Vec<usize>>>,
    max_order: u64,
}

fn skeleton(tests: &mut Tests, p: usize, order_limit: usize) -> Result<Skeleton, i32> {
    let mut adjacent = vec![true; p * p];
    for i in 0..p {
        adjacent[i * p + i] = false;
    }
    let mut sepsets: Vec<Option<Vec<usize>>> = vec![None; p * p];
    let mut order = 0usize;
    let mut done = false;
    while !done && adjacent.iter().any(|&edge| edge) && order <= order_limit {
        done = true;
        let frozen = adjacent.clone();
        let pairs: Vec<(usize, usize)> = (0..p)
            .flat_map(|x| (0..p).map(move |y| (x, y)))
            .filter(|&(x, y)| adjacent[x * p + y])
            .collect();
        for (x, y) in pairs {
            if !adjacent[y * p + x] {
                continue;
            }
            let neighbours: Vec<usize> = (0..p).filter(|&k| k != y && frozen[k * p + x]).collect();
            if neighbours.len() < order {
                continue;
            }
            if neighbours.len() > order {
                done = false;
            }
            let mut chosen: Vec<usize> = (0..order).collect();
            loop {
                let given: Vec<usize> = chosen.iter().map(|&index| neighbours[index]).collect();
                if tests.independent(x, y, &given)? {
                    adjacent[x * p + y] = false;
                    adjacent[y * p + x] = false;
                    sepsets[x * p + y] = Some(given);
                    break;
                }
                if !next_subset(&mut chosen, neighbours.len()) {
                    break;
                }
            }
        }
        order += 1;
    }
    Ok(Skeleton { adjacent, sepsets, max_order: order.saturating_sub(1) as u64 })
}

struct Ambiguity {
    marked: Vec<bool>,
    count: u64,
}

impl Ambiguity {
    fn mark(&mut self, p: usize, a: usize, b: usize, c: usize) {
        self.marked[(a * p + b) * p + c] = true;
        self.count += 1;
    }

    fn flags(&self, p: usize, a: usize, b: usize, c: usize) -> bool {
        self.marked[(a * p + b) * p + c] || self.marked[(c * p + b) * p + a]
    }
}

fn subsets_separating(
    tests: &mut Tests,
    a: usize,
    c: usize,
    b: usize,
    neighbours: &[usize],
    separating: &mut Vec<bool>,
) -> Result<u64, i32> {
    let mut found = 0u64;
    for mask in 0u64..(1u64 << neighbours.len()) {
        let given: Vec<usize> = neighbours
            .iter()
            .enumerate()
            .filter(|(position, _)| mask >> position & 1 == 1)
            .map(|(_, &node)| node)
            .collect();
        if tests.independent(a, c, &given)? {
            found += 1;
            separating.push(given.contains(&b));
        }
    }
    Ok(found)
}

fn check_triples(
    tests: &mut Tests,
    p: usize,
    skeleton: &mut Skeleton,
    neighbour_limit: usize,
    blocked: &mut [u64; 2],
) -> Result<Ambiguity, i32> {
    let adjacent = skeleton.adjacent.clone();
    let mut triples = Vec::new();
    for b in 0..p {
        for a in 0..p {
            if !adjacent[a * p + b] {
                continue;
            }
            for c in 0..p {
                if c != a && adjacent[b * p + c] && !adjacent[a * p + c] && a < c {
                    triples.push((a, b, c));
                }
            }
        }
    }
    let mut ambiguity = Ambiguity { marked: vec![false; p * p * p], count: 0 };
    for (a, b, c) in triples {
        let around_a: Vec<usize> = (0..p).filter(|&k| adjacent[k * p + a]).collect();
        let around_c: Vec<usize> = (0..p).filter(|&k| adjacent[k * p + c]).collect();
        for (node, around) in [(a, &around_a), (c, &around_c)] {
            if around.len() > neighbour_limit {
                *blocked = [node as u64, around.len() as u64];
                return Err(NEIGHBOURHOOD_TOO_LARGE);
            }
        }
        let mut separating = Vec::new();
        let found = subsets_separating(tests, a, c, b, &around_a, &mut separating)?
            + subsets_separating(tests, a, c, b, &around_c, &mut separating)?;
        if separating.is_empty() {
            separating.push(false);
        }
        let decision = if separating.iter().all(|&inside| inside) {
            2
        } else if separating.iter().all(|&inside| !inside) {
            1
        } else {
            3
        };
        for (from, to) in [(a, c), (c, a)] {
            let set = skeleton.sepsets[from * p + to].get_or_insert_with(Vec::new);
            match decision {
                2 if !set.contains(&b) => set.push(b),
                1 => set.retain(|&node| node != b),
                _ => {}
            }
        }
        if decision == 3 || found == 0 {
            ambiguity.mark(p, a, b, c);
        }
    }
    Ok(ambiguity)
}

fn separated_by(skeleton: &Skeleton, p: usize, x: usize, z: usize, y: usize) -> bool {
    [(x, z), (z, x)]
        .iter()
        .any(|&(from, to)| skeleton.sepsets[from * p + to].as_ref().is_some_and(|set| set.contains(&y)))
}

fn orient(p: usize, skeleton: &Skeleton, ambiguity: &Ambiguity) -> Vec<i8> {
    let g = &skeleton.adjacent;
    let mut pdag: Vec<i8> = g.iter().map(|&edge| i8::from(edge)).collect();
    let at = |x: usize, y: usize| x * p + y;
    for y in 0..p {
        for x in 0..p {
            if !g[at(x, y)] {
                continue;
            }
            for z in 0..p {
                if z == x || !g[at(y, z)] || g[at(x, z)] || separated_by(skeleton, p, x, z, y)
                    || ambiguity.flags(p, x, y, z)
                {
                    continue;
                }
                for end in [x, z] {
                    if pdag[at(end, y)] == 1 {
                        pdag[at(y, end)] = 0;
                    } else {
                        pdag[at(end, y)] = 2;
                        pdag[at(y, end)] = 2;
                    }
                }
            }
        }
    }
    loop {
        let before = pdag.clone();
        rule_one(&mut pdag, p, ambiguity);
        rule_two(&mut pdag, p);
        rule_three(&mut pdag, p, ambiguity);
        if pdag == before {
            return pdag;
        }
    }
}

fn column_major(p: usize, keep: impl Fn(usize, usize) -> bool) -> Vec<(usize, usize)> {
    (0..p).flat_map(|b| (0..p).map(move |a| (a, b))).filter(|&(a, b)| keep(a, b)).collect()
}

fn rule_one(pdag: &mut [i8], p: usize, ambiguity: &Ambiguity) {
    let search = pdag.to_vec();
    let at = |x: usize, y: usize| x * p + y;
    for (a, b) in column_major(p, |a, b| search[at(a, b)] == 1 && search[at(b, a)] == 0) {
        for c in 0..p {
            if !(search[at(b, c)] == 1 && search[at(c, b)] == 1 && search[at(a, c)] == 0 && search[at(c, a)] == 0) {
                continue;
            }
            if ambiguity.flags(p, a, b, c) {
                continue;
            }
            if pdag[at(b, c)] == 1 && pdag[at(c, b)] == 1 {
                pdag[at(b, c)] = 1;
                pdag[at(c, b)] = 0;
            } else if pdag[at(b, c)] == 0 && pdag[at(c, b)] == 1 {
                pdag[at(b, c)] = 2;
                pdag[at(c, b)] = 2;
            }
        }
    }
}

fn rule_two(pdag: &mut [i8], p: usize) {
    let search = pdag.to_vec();
    let at = |x: usize, y: usize| x * p + y;
    for (a, b) in column_major(p, |a, b| search[at(a, b)] == 1 && search[at(b, a)] == 1) {
        for c in 0..p {
            if !(search[at(a, c)] == 1 && search[at(c, a)] == 0 && search[at(c, b)] == 1 && search[at(b, c)] == 0) {
                continue;
            }
            if pdag[at(a, b)] == 1 && pdag[at(b, a)] == 1 {
                pdag[at(a, b)] = 1;
                pdag[at(b, a)] = 0;
            } else if pdag[at(a, b)] == 0 && pdag[at(b, a)] == 1 {
                pdag[at(a, b)] = 2;
                pdag[at(b, a)] = 2;
            }
        }
    }
}

fn rule_three(pdag: &mut [i8], p: usize, ambiguity: &Ambiguity) {
    let search = pdag.to_vec();
    let at = |x: usize, y: usize| x * p + y;
    for (a, b) in column_major(p, |a, b| search[at(a, b)] == 1 && search[at(b, a)] == 1) {
        let middles: Vec<usize> = (0..p)
            .filter(|&c| search[at(a, c)] == 1 && search[at(c, a)] == 1 && search[at(c, b)] == 1 && search[at(b, c)] == 0)
            .collect();
        'pairs: for first in 0..middles.len() {
            for second in first + 1..middles.len() {
                let (c1, c2) = (middles[first], middles[second]);
                if search[at(c1, c2)] != 0 || search[at(c2, c1)] != 0 || ambiguity.flags(p, c1, a, c2) {
                    continue;
                }
                if pdag[at(a, b)] == 1 && pdag[at(b, a)] == 1 {
                    pdag[at(a, b)] = 1;
                    pdag[at(b, a)] = 0;
                    break 'pairs;
                } else if pdag[at(a, b)] == 0 && pdag[at(b, a)] == 1 {
                    pdag[at(a, b)] = 2;
                    pdag[at(b, a)] = 2;
                    break 'pairs;
                }
            }
        }
    }
}

struct Inputs<'a> {
    levels: &'a [u32],
    df_values: &'a [u64],
    critical: &'a [f64],
    order_limit: usize,
    neighbour_limit: usize,
}

struct Graph {
    pdag: Vec<i8>,
    sepsets: Vec<Option<Vec<usize>>>,
    counts: [u64; 6],
}

/// The graph of one column-major code matrix, or a status with counts (the blocked node and degree for 3).
fn run_graph(codes: &[u8], rows: usize, inputs: &Inputs) -> Result<Graph, (i32, [u64; 6])> {
    let cols = inputs.levels.len();
    let mut tests = Tests {
        codes,
        rows,
        levels: inputs.levels,
        df_values: inputs.df_values,
        critical: inputs.critical,
        counts: Vec::new(),
        performed: 0,
        below_min_rows: 0,
    };
    let mut found = skeleton(&mut tests, cols, inputs.order_limit).map_err(|status| (status, [0; 6]))?;
    let sepsets = found.sepsets.clone();
    let mut blocked = [0u64; 2];
    let ambiguity = check_triples(&mut tests, cols, &mut found, inputs.neighbour_limit, &mut blocked)
        .map_err(|status| (status, [0, 0, 0, 0, blocked[0], blocked[1]]))?;
    let pdag = orient(cols, &found, &ambiguity);
    Ok(Graph {
        pdag,
        sepsets,
        counts: [tests.performed, tests.below_min_rows, ambiguity.count, found.max_order, 0, 0],
    })
}

/// Checks the shared buffers once and returns them as slices, or None when any is invalid.
#[allow(clippy::too_many_arguments)]
unsafe fn checked<'a>(
    codes: *const u8,
    rows: usize,
    cols: usize,
    levels: *const u32,
    df_values: *const u64,
    critical: *const f64,
    n_critical: usize,
    order_limit: usize,
    neighbour_limit: usize,
) -> Option<(&'a [u8], Inputs<'a>)> {
    if codes.is_null() || levels.is_null() || rows == 0 || cols < 2 || neighbour_limit > 30
        || (n_critical > 0 && (df_values.is_null() || critical.is_null()))
    {
        return None;
    }
    let codes = slice::from_raw_parts(codes, rows * cols);
    let levels = slice::from_raw_parts(levels, cols);
    let (df_values, critical) = if n_critical == 0 {
        (&[][..], &[][..])
    } else {
        (slice::from_raw_parts(df_values, n_critical), slice::from_raw_parts(critical, n_critical))
    };
    if levels.iter().any(|&level| !(2..=256).contains(&level))
        || (0..cols).any(|col| codes[col * rows..(col + 1) * rows].iter().any(|&code| u32::from(code) >= levels[col]))
        || df_values.windows(2).any(|pair| pair[0] >= pair[1])
        || critical.iter().any(|value| !value.is_finite())
    {
        return None;
    }
    Some((codes, Inputs { levels, df_values, critical, order_limit, neighbour_limit }))
}

/// # Safety
/// codes holds rows * cols codes column by column, each below its column's level; levels has cols entries;
/// df_values (ascending) and critical have n_critical entries; out_pdag has cols * cols writable entries,
/// out_sepsets cols * cols * cols and out_counts six.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn arboris_pc_stable(
    codes: *const u8,
    rows: usize,
    cols: usize,
    levels: *const u32,
    df_values: *const u64,
    critical: *const f64,
    n_critical: usize,
    order_limit: usize,
    neighbour_limit: usize,
    out_pdag: *mut i8,
    out_sepsets: *mut u8,
    out_counts: *mut u64,
) -> i32 {
    if out_pdag.is_null() || out_sepsets.is_null() || out_counts.is_null() {
        return INVALID;
    }
    let Some((codes, inputs)) =
        checked(codes, rows, cols, levels, df_values, critical, n_critical, order_limit, neighbour_limit)
    else {
        return INVALID;
    };
    let counts = slice::from_raw_parts_mut(out_counts, 6);
    let Ok(outcome) = catch_unwind(AssertUnwindSafe(|| run_graph(codes, rows, &inputs))) else {
        return INVALID;
    };
    match outcome {
        Ok(graph) => {
            let sepsets = slice::from_raw_parts_mut(out_sepsets, cols * cols * cols);
            sepsets.fill(0);
            for (pair, set) in graph.sepsets.iter().enumerate() {
                for &node in set.iter().flatten() {
                    sepsets[pair * cols + node] = 1;
                }
            }
            slice::from_raw_parts_mut(out_pdag, cols * cols).copy_from_slice(&graph.pdag);
            counts.copy_from_slice(&graph.counts);
            OK
        }
        Err((status, failed)) => {
            counts.copy_from_slice(&failed);
            status
        }
    }
}

/// One graph per resample: replicate r draws row indices[r * rows + i] of codes as its row i. Replicates run on
/// up to `threads` threads; each result depends only on its own indices, so the thread count never changes it.
///
/// # Safety
/// The code, level and critical-value buffers are as for arboris_pc_stable; indices holds replicates * rows row
/// numbers below rows; out_pdags has replicates * cols * cols writable entries and out_status replicates.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn arboris_pc_stable_resamples(
    codes: *const u8,
    rows: usize,
    cols: usize,
    levels: *const u32,
    df_values: *const u64,
    critical: *const f64,
    n_critical: usize,
    order_limit: usize,
    neighbour_limit: usize,
    indices: *const u32,
    replicates: usize,
    threads: usize,
    out_pdags: *mut i8,
    out_status: *mut i32,
) -> i32 {
    if indices.is_null() || out_pdags.is_null() || out_status.is_null() || replicates == 0 || threads == 0 {
        return INVALID;
    }
    let Some((codes, inputs)) =
        checked(codes, rows, cols, levels, df_values, critical, n_critical, order_limit, neighbour_limit)
    else {
        return INVALID;
    };
    let indices = slice::from_raw_parts(indices, replicates * rows);
    if indices.iter().any(|&row| row as usize >= rows) {
        return INVALID;
    }
    let pdags = slice::from_raw_parts_mut(out_pdags, replicates * cols * cols);
    let status = slice::from_raw_parts_mut(out_status, replicates);
    let chunk = replicates.div_ceil(threads.min(replicates));
    let finished = catch_unwind(AssertUnwindSafe(|| std::thread::scope(|scope| {
        for ((rows_part, pdag_part), status_part) in
            indices.chunks(chunk * rows).zip(pdags.chunks_mut(chunk * cols * cols)).zip(status.chunks_mut(chunk))
        {
            let inputs = &inputs;
            scope.spawn(move || {
                let mut resample = vec![0u8; rows * cols];
                for ((picked, pdag), slot) in
                    rows_part.chunks(rows).zip(pdag_part.chunks_mut(cols * cols)).zip(status_part.iter_mut())
                {
                    for col in 0..cols {
                        let source = &codes[col * rows..(col + 1) * rows];
                        for (target, &row) in resample[col * rows..(col + 1) * rows].iter_mut().zip(picked) {
                            *target = source[row as usize];
                        }
                    }
                    match run_graph(&resample, rows, inputs) {
                        Ok(graph) => {
                            pdag.copy_from_slice(&graph.pdag);
                            *slot = OK;
                        }
                        Err((code, _)) => {
                            pdag.fill(0);
                            *slot = code;
                        }
                    }
                }
            });
        }
    })));
    if finished.is_ok() { OK } else { INVALID }
}

/// # Safety
/// Same code and level buffers as arboris_pc_stable; given holds n_given column indices and out one f64.
#[no_mangle]
pub unsafe extern "C" fn arboris_g_square(
    codes: *const u8,
    rows: usize,
    cols: usize,
    levels: *const u32,
    x: usize,
    y: usize,
    given: *const usize,
    n_given: usize,
    out: *mut f64,
) -> i32 {
    if codes.is_null() || levels.is_null() || out.is_null() || rows == 0 || x >= cols || y >= cols || x == y
        || (n_given > 0 && given.is_null())
    {
        return INVALID;
    }
    let codes = slice::from_raw_parts(codes, rows * cols);
    let levels = slice::from_raw_parts(levels, cols);
    let given = if n_given == 0 { &[][..] } else { slice::from_raw_parts(given, n_given) };
    if given.iter().any(|&s| s >= cols || s == x || s == y)
        || levels.iter().any(|&level| !(2..=256).contains(&level))
        || (0..cols).any(|col| codes[col * rows..(col + 1) * rows].iter().any(|&code| u32::from(code) >= levels[col]))
    {
        return INVALID;
    }
    let mut tests = Tests {
        codes,
        rows,
        levels,
        df_values: &[],
        critical: &[],
        counts: Vec::new(),
        performed: 0,
        below_min_rows: 0,
    };
    *out = tests.g_square(x, y, given);
    OK
}
