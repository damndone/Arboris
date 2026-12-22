//! Original Stata values and raw input are committed independent oracle evidence.
use arboris_estimation::arboris_estimation_iv;

#[test]
fn exact_identification_against_stata() {
    let csv =
        include_str!("../../../tests/fixtures/postestimation/iv_two_endogenous_v1811/data.csv");
    let evidence =
        include_str!("../../../tests/eval_v1811/iv_two_endogenous_independent_evidence/stata.tsv");
    let mut columns = vec![Vec::new(); 6];
    for line in csv.lines().skip(1) {
        for (column, number) in columns.iter_mut().zip(line.split(',')) {
            column.push(number.parse::<f64>().unwrap());
        }
    }
    let n = columns[0].len();
    let intercept = vec![1.0; n];
    let design = [&intercept[..], &columns[1], &columns[2], &columns[3]].concat();
    let instruments = [&intercept[..], &columns[1], &columns[4], &columns[5]].concat();
    let mut result = [0.0; 4];
    let status = unsafe {
        arboris_estimation_iv(
            n,
            4,
            4,
            columns[0].as_ptr(),
            design.as_ptr(),
            instruments.as_ptr(),
            result.as_mut_ptr(),
        )
    };
    assert_eq!(status, 0);
    for (value, name) in result.into_iter().zip(["Intercept", "x1", "xe1", "xe2"]) {
        let key = format!("b_{name}\t");
        let independent: f64 = evidence
            .lines()
            .find_map(|line| line.strip_prefix(&key))
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        assert!((value - independent).abs() <= 1e-10 * independent.abs());
    }
}
