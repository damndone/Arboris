"""Verify the paired R and Stata synthetic group references, including probability tails."""

from collections import Counter, defaultdict
from pathlib import Path
import math
import sys

import numpy as np
import pandas as pd

from workbench.statistical_test_kernels import paired_t_test, posthoc_anova
from workbench.statistical_test_pairs import _apply_multiple_testing_correction, _welch_t_test, _pearson, _rank_correlations
from workbench.combinators.by_group import adjust_across_groups
from workbench.native_studentized_range import studentized_log_tail, range_critical
from workbench.econometrics.normalize import log_tail, log_joint_tail
from workbench.services.pack_registry import p7_pack_registry
from workbench import statistical_test_kernels as kernels
from workbench import statistical_test_pairs as pairs
from workbench.statistical_tests import run_statistical_tests


def prepare(folder):
    root = Path(__file__).resolve().parents[3] / "local"
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("Use the prepared ranges directory inside this checkout's local directory.")
    scenarios = [(3, 3*n-3) for n in (3, 12, 30, 120, 6, 9)]
    scenarios += [(k, sum(5+j%4*3 for j in range(1, k+1))) for k in (2, 4, 5, 9, 20)]
    with (folder/"quantiles.txt").open("x") as stata, (folder/"quantiles-r.txt").open("x") as r:
        for k, df in scenarios:
            q = float(range_critical(k, df, .05))
            print(k, df, repr(q), file=stata)
            print(k, df, q.hex(), file=r)


def check_ranges(d):
    def read(*files):
        return [list(map(float, line.split())) for name in files for line in (d / (name + '.txt')).read_text().splitlines()]
    r, s = (read('r'), read('stata', 'conditional', 'limits', 'locations', 'family', 'offsets', 'across'))
    assert len(r) == len(s) == 93

    def pack(method, data):
        opid = 'multiple_comparisons.' + method
        operation = p7_pack_registry.get(opid)
        req = dict(operation_id=opid, input_mode='typed', column_bindings=dict(group='g', value='x'), options=dict(fit_policy_version=7))
        frame = pd.DataFrame(dict(g=[k for k, group in data.items() for _ in group], x=np.concatenate(list(data.values()))))
        result = operation.execute(frame, operation.preflight(frame, req))
        operation.validate_result(result)
        return result['result']['comparisons'][0]

    def lp(row):
        return math.log(row['p_value']) if row['p_value'] else row['log_p_value']
    err = []
    for source, rows in [('R', r), ('Stata', s)]:
        buckets = defaultdict(list)

        def record(k, v):
            buckets[k].append(abs(v))

        def check(k, x, y, bound, rel=False):
            diff = abs(x - y) / (abs(y) if rel else 1.0)
            record(k, diff)
            if not diff <= bound:
                err.append((source, k, x, y, diff, bound))
        qs = {(int(k), int(df)): q for code, k, df, q, p in rows[66:77] if code == -4}
        assert len(qs) == 11
        for start, (size, dist) in enumerate(((3, 0.83456789), (12, 2.0), (30, 10.0), (120, 500.0), (6, 1e-06), (9, 0.0))):
            groups = {k: np.tile([-1.0, 0.0, 1.0], size // 3) + gap for k, gap in zip('ABC', [0.0, dist, 1 / 3])}
            result = posthoc_anova(groups, correction='tukey')
            for i, pair in enumerate(result['comparisons']):
                n, idx, df, q, delta, lo, hi, builtin, logp, regmean, rss = rows[start * 3 + i]
                assert (n, idx, df) == (size, i + 1, 3 * (size - 1))
                qse = math.sqrt(2 / df)
                record('coefficient_raw_gap', regmean - delta)
                record('Tukey_RSS_gap', rss - 2 * size)
                check('mean', pair['mean_difference'], delta, 1e-12)
                check('Tukey_log', lp(pair), logp, 1e-11)
                check('Tukey_CI', pair['ci_low'], delta - qs[3, df] * qse, 1e-12)
                check('Tukey_CI', pair['ci_high'], delta + qs[3, df] * qse, 1e-12)
                record('builtin_CI_gap', pair['ci_low'] - lo)
                record('builtin_p_gap', math.exp(logp) - builtin if math.isfinite(builtin) else math.inf)
                if i == 0 and n == 30:
                    print(source, 'Tukey 30x3 native direct product', builtin, math.exp(logp), pair['p_value'])
        for i, k in enumerate((2, 4, 5, 9, 20)):
            groups = {str(j): np.tile([-1.0, 0.0, 1.0], 2 + j % 4) + j / k for j in range(1, k + 1)}
            pair = next((a for a in posthoc_anova(groups, correction='tukey')['comparisons'] if {a['group1'], a['group2']} == {'1', str(k)}))
            zero, k0, df, q, delta, lo, hi, builtin, _ = rows[18 + i]
            minus, k1, df1, q1, direct, qcrit, pcrit = rows[23 + i]
            assert zero == 0 and minus == -1 and (k0 == k1 == k) and (df == df1)
            qse = math.sqrt(sum((2 * len(x) / 3 for x in groups.values())) / df * 0.5 * (1 / len(groups['1']) + 1 / len(groups[str(k)])))
            check('unequal_mean', pair['mean_difference'], delta, 1e-13)
            check('unequal_p_rel', pair['p_value'], direct, 1e-12, True)
            check('unequal_CI', pair['ci_low'], delta - qs[k, df] * qse, 1e-12)
            check('unequal_CI', pair['ci_high'], delta + qs[k, df] * qse, 1e-12)
            record('builtin_q_p_gap', pcrit - 0.05)
        for row in rows[28:64]:
            code, df, k, z, *p = row
            assert code == -2
            prob = log_joint_tail(z * z / k, int(k), df)
            check('F_log', prob, p[-1], 2e-12)
            if k == 1:
                assert prob == log_tail(z, df)
        pairs = posthoc_anova({'A': [0] * 5, 'B': [3] * 5, 'C': [1, 2, 1, 2, 3]}, correction='bonferroni')['comparisons']
        assert pairs[0]['p_value'] is None
        for pair, (code, mu, t, df, p) in zip(pairs[1:], rows[64:66], strict=True):
            assert code == -3 and df == 4
            check('one_constant_t_rel', pair['statistic'], t, 1e-14, True)
            check('one_constant_p_rel', pair['p_value'], p, 1e-14, True)
        for code, k, df, qcrit, p in rows[66:77]:
            assert code == -4 and qcrit == range_critical(int(k), int(df), 0.05)
            check('critical_p', p, 0.05, 1e-12)
        for code, scale, t, p, *raw in rows[77:80]:
            assert code == -5
            row = paired_t_test(np.array([1.0, 3.0, 2.0, 1.0, 2.0]) * scale, np.zeros(5))
            check('paired_t_rel', row['statistic'], t, 1e-13, True)
            check('paired_p_rel', row['p_value'], p, 1e-13, True)
            if raw:
                record('paired_raw_p_rel', row['p_value'] / raw[1] - 1)
            record('paired_builtin_p_rel', row['p_value'] / p - 1)
            check('paired_p_same_t', math.log(row['p_value']), log_tail(row['statistic'], 4), 2e-12)
        for code, v, p in rows[80:82]:
            assert code == -6
            row = dict(p_value=v)
            tail = dict(p_value=None, log_p_value=-810.0, p_value_display='< 5e-324')
            _apply_multiple_testing_correction({'part': dict(results=[row, tail, dict(tail), dict(p_value=0.6), dict(p_value=None)])})
            check('adjusted_p_rel', row['p_value_corrected'], p, 1e-15, True)
        x = np.arange(1200)
        frame = pd.DataFrame(dict(a=x, b=x + x % 13 * 2))
        group = pd.DataFrame({'x': np.r_[np.tile([-1.0, 0.0, 1.0], 80) + 500, np.zeros(240)], 'by': np.repeat(['a', 'b'], 240)})
        for i, row in enumerate((_welch_t_test(group, 'x', 'by'), _pearson(frame, 'a', 'b'), _rank_correlations(frame, 'a', 'b')[0])):
            code, kind, stat, df, p = rows[82 + i]
            assert code == -7 and kind == i + 1
            check('contrast_stat_rel', row['statistic'], stat, 1e-14, True)
            record('contrast_raw_log_gap', lp(row) - p)
            t = stat if kind == 1 else abs(stat) * math.sqrt(df / ((1 - stat) * (1 + stat)))
            check('contrast_log_same_stat', log_tail(t, df), p, 2e-12)
            if kind == 1:
                check('Welch_log', lp(row), p, 2e-12)
        for code, n, q, df, gh, welch, scheffe, fitrss, directrss, direct in rows[85:87]:
            assert code == -8
            groups = {k: np.tile([-1.0, 0.0, 1.0], int(n) // 3) + gap for k, gap in zip('abc', [0.0, 10.0 if n == 30 else 500.0, 1 / 3])}
            g = pack('games_howell', groups)
            f = pack('scheffe', groups)
            check('GH_log', lp(g), gh, 2e-12)
            check('Scheffe_log', lp(f), direct, 2e-12)
            record('Scheffe_raw_log_gap', lp(f) - scheffe)
            record('RSS_gap', fitrss - directrss)
            check('Welch_group_log', log_tail(q / math.sqrt(2), df), welch, 2e-12)
        code, f, p, eta, tuk, bon, gh, sch = rows[87]
        assert code == -9
        for offset in [0, 2 ** 50, 2 ** 53, -2 ** 60]:
            groups = {k: np.array(g) + offset for k, g in zip('abc', [[1, 3, 1, 2, 4], [3, 3, 4, 2, 4], [2, 1, 2, 3, 5]])}
            for method, expected in [('tukey', tuk), ('bonferroni', bon)]:
                row = posthoc_anova(groups, correction=method)
                for measured, wanted in [(row['statistic'], f), (row['p_value'], p), (row['effect_size']['value'], eta), (row['comparisons'][0]['p_value'], expected)]:
                    check('offset_rel', measured, wanted, 1e-13, True)
            for method, expected in [('games_howell', gh), ('scheffe', sch)]:
                check('offset_rel', pack(method, groups)['p_value'], expected, 1e-13, True)
        for code, k, df, q, bound in rows[88:92]:
            assert code == -10 and bound < math.log(math.ulp(1.0) / 4) and (studentized_log_tail(q, int(k), df) == 0)
        code, num, holm, bh = rows[92]
        tests = [dict(test_id='effect', p_value=p) for p in [None, 0.026, 0.6, None]]
        tests[0].update(log_p_value=-810.0, p_value_display='< 5e-324')
        adjust_across_groups(tests)
        assert code == -11 and tests[1]['groups_in_adjustment'] == num == 3
        for method, p in [('holm', holm), ('bh', bh)]:
            check('across_rel', tests[1]['p_value_' + method + '_across_groups'], p, 1e-14, True)
        for k, v in buckets.items():
            print(source, k, len(v), max(v))
    print('R and Stata range rows', len(r), len(s), 'deviations', len(err))
    assert not err, err


def fixture_rows():
    y = np.array([1.25, 3.5, 2., 4.25, 5., 2.75, 6.5, 3.25, 7., 4.5, 8.25, 5.75])
    missing = pd.DataFrame(dict(y=np.r_[np.nan, y[1:]], z=y[::-1],
                                g=pd.array([*list(np.arange(11) % 3), None], dtype="Int64")))
    mixed = pd.DataFrame(dict(y=y, g=[1, "1", "01", 2] * 3))
    duplicate = pd.DataFrame(dict(y=[1., 3., 2., 5., 4., 8.], g=[0, 0, 1, 1, 2, 2]),
                             index=[4, 4, 2, 2, 9, 9])
    groups = dict(a=[6, 7, 3, 2], b=[9, 1, 6, 8], c=[9, 7, 6, 4])
    def run(frame):
        return run_statistical_tests(frame, analysis_columns=list(frame), dataset_sha256="0"*64,
                                     lineage_parent="group-reference")
    return run(missing), run(mixed), pairs._anova(duplicate, "y", "g"), kernels.posthoc_anova(groups, correction="bonferroni")


def check_spreads(folder, source):
    deviations = defaultdict(list)
    counter = Counter()
    fixtures = fixture_rows()

    def compare(label, actual, expected, bound=1e-13):
        gap = abs(actual/expected-1)
        assert gap <= bound, (source, label, actual, expected, gap)
        deviations[label+"_rel"].append(gap)

    def tail(row, expected):
        logged = row["log_p_value"]
        assert abs(logged-expected) <= 1e-10, (source, key, logged, expected)
        deviations[key+"_log"].append(abs(logged-expected))
        target = math.exp(expected)
        if target:
            assert math.isclose(row["p_value"], target, rel_tol=1e-11, abs_tol=math.ulp(target))
        else:
            assert row["p_value"] is None and row["p_value_display"] == "< 5e-324"

    for line in (folder/f"{source}.txt").read_text().splitlines():
        key, *tokens = line.split()
        counter[key] += 1
        numbers = [float(value) if value != "." else math.nan for value in tokens]
        n = int(numbers[0])
        if key == "spread":
            _, rss, ratio, lp, raw = numbers
            assert rss == 60
            base = np.tile([-1., 0., 1.], 10)
            groups = dict(a=base, b=base+n, c=base-n)
            row = kernels.posthoc_anova(groups, correction="tukey")
            compare(key, row["statistic"], ratio, 1e-14)
            tail(row, lp)
            print(source, "spread", n, "direct", ratio, "model", raw)
        elif key == "effect":
            groups = {label: np.array(values)+2**53 for label, values in zip(
                (2, "2", '"2"'), ([1, 3, 1, 2, 4], [3, 3, 4, 2, 4], [2, 1, 2, 3, 5]), strict=True)}
            for fn, goal in zip((kernels.eta_squared, kernels.omega_squared), numbers, strict=True):
                outcome = fn(groups)
                assert outcome["nobs"] == 15
                compare(key, outcome["value"], goal)
        elif key == "unit":
            unit = math.ldexp(1., n)
            x = np.array([1., 3., 2., 1., 2.])*unit
            y = x+2*unit
            one = kernels.one_sample_t_test(x, population_mean=0)
            frame = pd.DataFrame(dict(y=np.r_[x, y], g=list("aaaaabbbbb")))
            two = pairs._welch_t_test(frame, "y", "g")
            group = kernels.posthoc_anova(dict(a=x, b=y, c=x+unit), correction="tukey")
            d = kernels.cohens_d(x, y)
            measured = [row[field] for row in (one, two, group) for field in ("statistic", "p_value")]
            measured += [d["value"], d["pooled_sd"]/unit]
            measured += [one["confidence_interval"][field]/unit for field in ("lower", "upper")]
            for value, goal in zip(measured, numbers[1:], strict=True):
                compare(key, value, goal)
        elif key == "signed":
            _, z, lp = numbers
            compare(key, math.sqrt(1.5*n*(n+1)/(2*n+1)), z)
            tail(kernels.wilcoxon_signed_rank(np.arange(1., n+1.), np.zeros(n)), lp)
        elif key == "groups":
            _, z, logu, h, logh, *raw = numbers
            split = pd.DataFrame(dict(y=np.arange(2*n), g=np.repeat(["a", "b"], n)))
            u = pairs._mann_whitney_u(split, "y", "g")
            k = pairs._kruskal_wallis(split, "y", "g")
            compare(key, (abs(u["statistic"]-n*n/2)-.5)/math.sqrt(n*n*(2*n+1)/12), z)
            compare(key, k["statistic"], h)
            if raw:
                compare("kwallis", k["statistic"], raw[0])
            tail(u, logu)
            tail(k, logh)
        elif key in ("order", "ties"):
            if key == "order":
                x = np.arange(n)
                y = x.copy()
                if numbers[1]:
                    y[:2] = y[1::-1]
            else:
                x = np.repeat(np.arange(n), 2)
                y = -x
            row = pairs._rank_correlations(pd.DataFrame(dict(x=x, y=y)), "x", "y")[1]
            tail(row, numbers[2])
        elif key == "chi":
            row = pairs._chi_square(pd.DataFrame([[n, 1], [1, n]]), "a", "b")
            compare(key, row["statistic"], numbers[1])
            tail(row, numbers[2])
        elif key == "exact":
            table = pd.DataFrame([[n, 1], [1, n+int(numbers[1])]])
            row = pairs._fisher_exact(table, "a", "b")
            tail(row, numbers[2])
            if len(numbers) == 4 and numbers[3]:
                compare("fisher", row["p_value"], numbers[3], 1e-11)
        elif key == "variance":
            values = np.tile([-1., 1., -.5, .5], n//4)
            rows = kernels.variance_and_normality_tests(dict(a=values, b=10*values))
            for j in (0, 1):
                compare(key, rows[j]["statistic"], numbers[1+2*j])
                tail(rows[j], numbers[2+2*j])
        elif key == "reference":
            _, f, p = numbers
            output = fixtures[n-1]
            if n < 3:
                evidence = output["evidence"]["results"]
                rows = [output["anova"]["results"][2-n], *(evidence[12:15] if n == 1 else evidence[6:9])]
                if n == 2:
                    assert len(evidence) == 12
                    ordered = sorted(evidence, key=lambda row: row["p_value"])
                    assert ordered[9] in rows and all(item["p_value_corrected"] == 1 for item in ordered[10:])
                    for row in ordered[:10]:
                        compare("adjusted", row["p_value_corrected"], p*12/10, 1e-14)
            else:
                rows = [output]
            for row in rows:
                compare("reference_F", row["statistic"], f, 1e-14)
                compare("reference_p", row["p_value"], p, 1e-14)
        else:
            raise ValueError(key)
    assert counter == Counter(spread=4, effect=1, unit=5, signed=2, groups=2, order=4, ties=2,
                              chi=2, exact=4, variance=2, reference=4)
    for field, gaps in deviations.items():
        print(source, field, len(gaps), max(gaps))
    print(source, sum(counter.values()), "checked")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled.")
    if len(sys.argv) == 3 and sys.argv[1] == "inputs":
        prepare(Path(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] == "verify":
        check_ranges(Path(sys.argv[2]))
        for name in ("r", "stata"):
            check_spreads(Path(sys.argv[3]), name)
    else:
        raise SystemExit("Use inputs RANGES_DIR or verify RANGES_DIR SPREADS_DIR.")
