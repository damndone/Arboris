"""Check underflow on the log scale from each program's own test statistic."""
import inspect
import math
import sys
from collections.abc import Mapping

from ..econometrics.normalize import log_beta_tail, log_joint_tail, log_tail
from .syntax import literal, refuse

R_F_TAIL = """wb_log_f <- function(value, q, df) {
  a <- df/2
  b <- q/2
  s <- log(value) + log(q) - log(df)
  lx <- -max(s,0)-log1p(exp(-abs(s)))
  base <- log(-expm1(lx))
  rate <- 1-(b-1)*exp(lx)/(-a*expm1(lx))
  if (!is.finite(rate) || rate <= 0) stop("Check the F statistic and degrees of freedom.")
  density <- function(z) exp(-z/rate + (b-1)*(log(-expm1(lx-z/(rate*a)))-base))
  area <- integrate(density,0,Inf,rel.tol=5e-14)$value
  a*lx-log(a)-lbeta(a,b)+(b-1)*base+log(area)-log(rate)
}"""

STATA_TAILS = """mata:
real scalar wb_stirling_remainder(real scalar x)
{
    real scalar z
    z = 1/x^2
    return((1/12+z*(-1/360+z*(1/1260+z*(-1/1680+z*(1/1188-z*691/360360)))))/x)
}
real scalar wb_log_beta(real scalar s, real scalar a, real scalar b)
{
    real scalar lx, x, c, d, w, f, k, j, h, e, norm
    lx = -max((s,0)) - ln1p(exp(-abs(s)))
    x = exp(lx)
    c = 1
    if (a<10) norm = lngamma(a+b)-lngamma(a)
    else norm = b*ln(a)+(a+b-.5)*ln1p(b/a)-b+wb_stirling_remainder(a+b)-wb_stirling_remainder(a)
    d = f = 1/(-expm1(lx)-(b-1)*x/(a+1))
    for (j=1; j<=1024; j++) {
        for (k=0; k<2; k++) {
            h = a + 2*j
            if (k==0) w = j*(b-j)*x/((h-1)*h)
            else w = -(a+j)*(a+b+j)*x/(h*(h+1))
            d = 1/(1+w*d)
            c = 1+w/c
            e = c*d
            f = f*e
        }
        if (abs(e-1)<1e-15) return(a*lx+b*ln(-expm1(lx))+norm-lngamma(b)+ln(f/a))
    }
    return(.)
}
real scalar wb_log_gamma(real scalar x, real scalar a)
{
    real scalar s, f, k
    f = s = 1
    for (k=1; k<=2048; k++) {
        f = f*(a-k)/x
        s = s+f
        if (abs(f)<=abs(s)*1e-16) return((a-1)*ln(x)-x-lngamma(a)+ln(s))
    }
    return(.)
}
end"""


def checked_logs(step):
    logs = step.parameters.get("log_probabilities", {})
    tests = step.expected.get("statistics", {})
    if not isinstance(logs, Mapping) or not logs.keys() <= tests.keys():
        refuse("Log probabilities must identify fitted tests.")
    if step.parameters.get("fit_policy_version", 1) >= 7:
        for term, row in tests.items():
            p = row.get("p_value")
            if row.get("distribution") and row.get("value") is not None and term not in logs and (
                    p is None or 0 < p < sys.float_info.min):
                refuse(f"Missing log probability for {term}. Refit before exporting.")
    return logs


def check_tail(step, ctx, result, term, log_p, distribution, expressions):
    name = literal(term, ctx.language)
    if type(log_p) not in (float, int) or not math.isfinite(log_p) or log_p >= 0:
        refuse(f"Invalid log probability for {term}. Regenerate the script from the fitted model.")
    probability = step.expected["statistics"][term].get("p_value")
    if probability != (math.exp(log_p) or None):
        refuse(f"Probability for {term} disagrees with its log. Regenerate from the fitted model.")
    lines = []
    t = distribution == "t"
    value = expressions["value"]
    df = expressions.get("df")
    denominator = expressions.get("df_denominator")
    joint = distribution in ("F", "chi2")
    if not value or (t or joint) and not df or distribution == "F" and not denominator:
        refuse(f"Missing statistic or degrees of freedom for {term}. Refit before exporting.")
    if ctx.language == "python":
        if "log_tail" not in ctx.helpers:
            ctx.helpers.add("log_tail")
            lines += ["from scipy import special", inspect.getsource(log_beta_tail), inspect.getsource(log_tail)]
        if joint and "joint_tail" not in ctx.helpers:
            ctx.helpers.add("joint_tail")
            lines.append(inspect.getsource(log_joint_tail))
        formula = (f"log_joint_tail({value}, {df}, {denominator})" if joint
                   else f"log_tail(abs({value}), {df if t else None})")
        lines += [f"wb_log_p = {formula}",
                  f"{result}.setdefault('log_p', {{}})[{name}] = wb_log_p",
                  f"{expressions['p_value']} = math.exp(wb_log_p) or None"]
    elif ctx.language == "r":
        if joint and denominator:
            if "log_f" not in ctx.helpers:
                ctx.helpers.add("log_f")
                lines.append(R_F_TAIL)
            prob = f"wb_log_f({value}, {df}, {denominator})"
        elif joint:
            prob = f"pchisq({value}, {df}, lower.tail=FALSE, log.p=TRUE)"
        else:
            prob = "log(2) + " + (f"pt(-abs({value}), {df}, log.p=TRUE)" if t else f"pnorm(-abs({value}), log.p=TRUE)")
        lines += [f"wb_log_p <- {prob}", f"{result}$log_p[[{name}]] <- wb_log_p",
                  f"{expressions['p_value']} <- if (exp(wb_log_p)>0) exp(wb_log_p) else NA_real_"]
    else:
        if t or joint:
            lines += [f"scalar wb_stat = {value}", f"scalar wb_df = {df}"]
            if denominator:
                lines += [f"scalar wb_den = {denominator}"]
            if "log_statistic" not in ctx.helpers:
                ctx.helpers.add("log_statistic")
                lines.append(STATA_TAILS)
            w, d, h = ('st_numscalar("wb_stat")', 'st_numscalar("wb_df")', 'st_numscalar("wb_den")')
            if t:
                formula = f'wb_log_beta(2*ln(abs({w}))-ln({d}),{d}/2,.5)'
            elif denominator:
                formula = f'wb_log_beta(ln({w})+ln({d})-ln({h}),{h}/2,{d}/2)'
            else:
                formula = f'wb_log_gamma({w}/2,{d}/2)'
            lines.append(f'mata: st_numscalar("wb_log_p",{formula})')
        else:
            lines.append(f"scalar wb_log_p = ln(2)+lnnormal(-abs({value}))")
        label = "Log upper-tail probability" if joint else "Log two-sided probability"
        lines.append(f'display "{label} for {name[1:-1]} = " %24.17g wb_log_p')
        expressions["p_value"] = "exp(wb_log_p)"
    return lines + ctx.numeric_check(step, "statistics.log_p_value", "wb_log_p", log_p)
