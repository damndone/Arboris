"""Independent oracle. Complete pairs, frequency weights, Stata ranks, sample moments and two-sided t."""
from fractions import Fraction as Q
from math import sqrt, log
from statistics import mean, median, variance

from scipy.stats import t

VERSION = "rational-t-1"
COUNTS = {"missing", "valid", "distinct", "observations", "degrees of freedom"}
FAMILIES = """
counts:valid/missing missing/observations distinct/valid
description:mean/median sum/mean minimum/maximum
dispersion:median/mean variance/standard_deviation standard_deviation/standard_error first_quartile/median third_quartile/maximum
weight:weighted_mean/mean group_mean/mean
probability:joint_probability/conditional_probability conditional_probability/joint_probability complement/proportion proportion/weighted_proportion
sampling:standard_error/standard_deviation degrees_of_freedom/valid
interval:lower_bound/mean upper_bound/lower_bound
hypothesis:t_statistic/p_value p_value/adjusted_p_value
linear:correlation/slope
comparison:mean_difference/paired_standard_error paired_standard_error/standard_error
time:growth_rate/relative_change log_change/growth_rate
scale:percentage_points/relative_change
multistep:ratio_of_means/mean_of_ratios mean_of_ratios/ratio_of_means
linear:slope/intercept
time:relative_change/growth_rate
weight:weighted_proportion/proportion
linear:intercept/slope
description:maximum/minimum
dispersion:interquartile_range/standard_deviation
interval:margin_of_error/standard_error
hypothesis:adjusted_p_value/p_value
multistep:coefficient_of_variation/standard_deviation
"""


def structures():
    for row in FAMILIES.strip().splitlines():
        family, fields = row.split(":")
        for pair in fields.split():
            yield (family, *pair.replace("_", " ").split("/"))


def results(data):
    x, y, w, group = zip(*(r for r in data if r[0] is not None))
    n = len(x)
    a, b = mean(map(Q, x)), mean(map(Q, y))
    var = variance(list(map(Q, x)))
    denom = sum((v-a)**2 for v in x)
    cross = sum((v-a)*(u-b) for v, u in zip(x, y))
    slope = cross/denom
    se = sqrt(var/n)
    critical = t.ppf(.975, n-1)
    p = float(2*t.sf(abs(float(a-10)/se), n-1))
    ordered = sorted(x)
    i, j = n//4, 3*n//4
    lo, hi = (Q(ordered[k-1]+ordered[k], 2) if n % 4 == 0 else ordered[k] for k in (i, j))
    event = [v > 10 for v in x]
    yes = sum(z and g == 1 for z, g in zip(event, group))
    count = group.count(1)
    share, base = Q(sum(event), n), Q(sum(v > 10 for v in y), n)
    return {
        "valid": n, "missing": len(data)-n, "observations": len(data), "distinct": len(set(x)),
        "mean": a, "median": median(list(map(Q, x))), "sum": sum(x), "minimum": min(x), "maximum": max(x),
        "first quartile": lo, "third quartile": hi, "interquartile range": hi-lo, "variance": var,
        "standard deviation": sqrt(var), "standard error": se, "degrees of freedom": n-1,
        "weighted mean": Q(sum(v*u for v, u in zip(x, w)), sum(w)),
        "group mean": Q(sum(v for v, g in zip(x, group) if g == 1), count),
        "conditional probability": Q(yes, count), "joint probability": Q(yes, n),
        "proportion": share, "complement": 1-share,
        "weighted proportion": Q(sum(v*u for v, u in zip(event, w)), sum(w)),
        "lower bound": float(a)-se*critical, "upper bound": float(a)+se*critical, "margin of error": se*critical,
        "t statistic": float(a-10)/se, "p value": p, "adjusted p value": min(1, 2*p),
        "correlation": float(cross)/sqrt(denom*sum((u-b)**2 for u in y)), "slope": slope, "intercept": b-a*slope,
        "mean difference": a-b, "paired standard error": sqrt(variance([Q(v-u) for v,u in zip(x,y)])/n),
        "growth rate": Q(x[-1]-x[0],x[0]), "log change": log(x[-1]/x[0]),
        "relative change": (share-base)/base, "percentage points": 100*(share-base),
        "ratio of means": a/b, "mean of ratios": mean([Q(v,u) for v,u in zip(x,y)]),
        "coefficient of variation": sqrt(var)/float(a),
    }


def crosscheck(data, values):
    import numpy as np
    from scipy.stats import linregress, ttest_1samp

    x, y, w, _ = np.asarray([r for r in data if r[0] is not None]).T
    fit = linregress(x, y)
    test = ttest_1samp(x, 10)
    checks = {"mean": x.mean(), "standard deviation": x.std(ddof=1), "median": np.median(x),
              "weighted mean": np.average(x, weights=w), "p value": test.pvalue, "t statistic": test.statistic,
              "slope": fit.slope, "intercept": fit.intercept, "correlation": fit.rvalue}
    for field, actual in checks.items():
        if not np.isclose(float(values[field]), actual, atol=1e-12, rtol=1e-12):
            raise ValueError(f"Oracle disagreement on {field}")


def display(field, value):
    from decimal import Decimal, ROUND_HALF_EVEN, localcontext
    with localcontext() as ctx:
        ctx.prec = 60
        d = Decimal(value.numerator) / Decimal(value.denominator) if isinstance(value, Q) else Decimal(str(value))
        return str(d.quantize(Decimal(1 if field in COUNTS else "0.000001"), rounding=ROUND_HALF_EVEN))
