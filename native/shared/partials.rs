/// Disjoint floating-point partials in increasing magnitude, or None if the scratch space is exhausted.
pub(crate) fn partials(
    values: impl IntoIterator<Item = f64>,
    partials: &mut [f64],
) -> Option<&[f64]> {
    let mut used = 0;
    for mut term in values {
        let mut kept = 0;
        for index in 0..used {
            let mut prior = partials[index];
            if term.abs() < prior.abs() {
                std::mem::swap(&mut term, &mut prior);
            }
            let rounded = term + prior;
            let residual = prior - (rounded - term);
            if residual != 0.0 {
                partials[kept] = residual;
                kept += 1;
            }
            term = rounded;
        }
        if term != 0.0 {
            *partials.get_mut(kept)? = term;
            kept += 1;
        }
        used = kept;
    }
    Some(&partials[..used])
}
