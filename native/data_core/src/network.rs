use std::slice;

fn path_summaries(neighbours: &[Vec<u16>], summaries: &mut [i64], scores: &mut [f64]) -> i32 {
    let n = neighbours.len();
    let width = summaries.len() / n;
    let mut queue = Vec::with_capacity(n);
    let mut predecessors = vec![Vec::new(); n];
    let mut paths = vec![0.0_f64; n];
    let mut dependency = vec![0.0_f64; n];
    let mut distance = vec![usize::MAX; n];
    let mut components = 0;
    scores.fill(0.0);
    for (source, row) in summaries.chunks_exact_mut(width).enumerate() {
        paths.fill(0.0);
        dependency.fill(0.0);
        distance.fill(usize::MAX);
        for list in &mut predecessors {
            list.clear();
        }
        paths[source] = 1.0;
        distance[source] = 0;
        queue.clear();
        queue.push(source);
        let mut head = 0;
        let mut farness = 0;
        while head < queue.len() {
            let node = queue[head];
            head += 1;
            let next = distance[node] + 1;
            for &other in &neighbours[node] {
                let other = other as usize;
                if distance[other] == usize::MAX {
                    distance[other] = next;
                    farness += next;
                    queue.push(other);
                }
                if distance[other] == next {
                    paths[other] += paths[node];
                    if !paths[other].is_finite() {
                        return 0;
                    }
                    predecessors[other].push(node as u16);
                }
            }
        }
        for &node in queue.iter().rev() {
            for &before in &predecessors[node] {
                let before = before as usize;
                dependency[before] += paths[before] / paths[node] * (1.0 + dependency[node]);
            }
            if node != source {
                scores[node] += dependency[node];
            }
        }
        row[0] = (queue.len() - 1) as i64;
        row[1] = farness as i64;
        if distance[..source].iter().all(|&d| d == usize::MAX) {
            components += 1;
        }
        if queue.len() < n {
            let unreachable = distance
                .iter()
                .enumerate()
                .filter(|(_, &d)| d == usize::MAX);
            for (slot, (node, _)) in row[2..].iter_mut().zip(unreachable) {
                *slot = node as i64;
            }
        }
    }
    components
}

/// Return the number of undirected component representatives, or zero on path-count overflow.
/// # Safety
/// Matrix addresses n squared doubles. Summary has n rows of 2 + limit signed 64-bit slots
/// (reachable count, distance sum, then up to limit unreachable indices). Scores holds n doubles.
/// All buffers must be aligned and disjoint.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_network_paths(
    matrix: *const f64,
    n: usize,
    column_major: u8,
    limit: usize,
    summary: *mut i64,
    scores: *mut f64,
) -> i32 {
    if matrix.is_null()
        || !matrix.is_aligned()
        || n == 0
        || n > u16::MAX as usize
        || n > isize::MAX as usize / 8 / n
        || column_major > 1
        || limit > n
        || n > isize::MAX as usize / 8 / (2 + limit)
        || summary.is_null()
        || !summary.is_aligned()
        || scores.is_null()
        || !scores.is_aligned()
    {
        return -1;
    }
    let matrix = slice::from_raw_parts(matrix, n * n);
    let mut neighbours = vec![Vec::new(); n];
    for (i, block) in matrix.chunks_exact(n).enumerate() {
        for (j, &edge) in block.iter().enumerate() {
            if edge == 1.0 {
                let (from, to) = if column_major == 1 { (j, i) } else { (i, j) };
                neighbours[from].push(to as u16);
            } else if edge != 0.0 {
                return -1;
            }
        }
    }
    path_summaries(
        &neighbours,
        slice::from_raw_parts_mut(summary, n * (2 + limit)),
        slice::from_raw_parts_mut(scores, n),
    )
}

fn representative(parents: &mut [usize], mut node: usize) -> usize {
    while node != parents[node] {
        parents[node] = parents[parents[node]];
        node = parents[node];
    }
    node
}

/// Summarize finite, nonnegative, loop-free weighted graphs. Status 1 requests
/// reference validation for unsupported values, asymmetry or overflow risk.
/// # Safety
/// Matrix addresses n squared aligned doubles. Summary has two disjoint usize slots.
#[no_mangle]
pub unsafe extern "C" fn arboris_data_weight_graph(
    matrix: *const f64,
    n: usize,
    symmetry_atol: f64,
    summary: *mut usize,
) -> i32 {
    if matrix.is_null()
        || !matrix.is_aligned()
        || n == 0
        || n > isize::MAX as usize / 8 / n
        || summary.is_null()
        || !summary.is_aligned()
        || !(symmetry_atol >= 0.0)
    {
        return -1;
    }
    let matrix = slice::from_raw_parts(matrix, n * n);
    let mut parents: Vec<_> = (0..n).collect();
    let mut edges = 0;
    let mut components = n;
    for (i, row) in matrix.chunks_exact(n).enumerate() {
        for (j, &weight) in row.iter().enumerate() {
            if weight == 0.0 {
                continue;
            }
            if i == j
                || !(0.0..=f64::MAX / 2.0).contains(&weight)
                || (symmetry_atol.is_finite() && (weight - matrix[j * n + i]).abs() > symmetry_atol)
            {
                return 1;
            }
            edges += 1;
            if components > 1 {
                let left = representative(&mut parents, i);
                let right = representative(&mut parents, j);
                if left != right {
                    parents[right] = left;
                    components -= 1;
                }
            }
        }
    }
    *summary = edges;
    *summary.add(1) = components;
    0
}
