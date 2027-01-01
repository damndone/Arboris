"""Reproduce the executed affine design and express all inference in the original units."""
from __future__ import annotations

import math
import sys

from ..data_v2 import exact_contrast_unit
from ..econometrics.fit_support import column_scales, far_from_one
from .syntax import identifier, literal, refuse


def linear_coordinates(parameters, packet, frame):
    x = [name for name in parameters["x"] if name not in parameters["categorical_x"]]
    shifts = {}
    for name, raw in (packet.get("linear_origins") or {}).items():
        try:
            shifts[name] = int(raw) if str(raw).lstrip("-").isdigit() else float(raw)
        except (ValueError, TypeError, OverflowError):
            refuse(f"Invalid recorded origin for {name}. Refit before exporting.")
    units, integer_units = {}, {}
    for name in x:
        if name in shifts or name not in frame or frame[name].dtype.kind not in "iuf":
            continue
        values = frame[name]
        size = column_scales([values.min(),values.max()]) if values.notna().any() else None
        if size is not None and far_from_one(size):
            units[name] = float(size)
            if values.dtype.kind in "iu":
                low, high = int(values.min()), int(values.max())
                if high - low > 2**54 and (unit := exact_contrast_unit(values, low, high)):
                    integer_units[name] = unit
    if not shifts and not units:
        return
    if packet.get("omitted_terms"):
        refuse("Remove aliased terms before exporting a rescaled design: " + ", ".join(x))
    parameters["linear_coordinates"] = {"version":1, "shifts":shifts, "units":units}
    if integer_units:
        parameters["linear_coordinates"]["integer_units"] = integer_units


def checked_coordinates(p):
    if "linear_coordinates" not in p:
        return {}, {}
    meta = p["linear_coordinates"]
    if (not isinstance(meta,dict) or set(meta) - {"integer_units"} != {"version","shifts","units"}
            or type(meta["version"]) is not int or meta["version"] != 1):
        refuse("Unknown linear coordinate policy. Regenerate the analysis script.")
    x = set(p["x"]).difference(p.get("categorical_x", ()))
    shifts, units = meta["shifts"], meta["units"]
    for records, names in ((shifts, x | {p["y"]}), (units, x)):
        if not isinstance(records,dict) or not records.keys() <= names:
            refuse("Coordinates must name only the fitted additive variables.")
        for name, value in records.items():
            identifier(name)
            if (type(value) not in (float,int) or not -sys.float_info.max <= value <= sys.float_info.max
                    or (records is shifts and type(value) is int and not -(2**63) <= value < 2**64)
                    or (records is units and (value < sys.float_info.min or math.frexp(value)[0] != .5))):
                refuse(f"Invalid offset or power-of-two scale for {name}. Refit before exporting.")
    proof = meta.get("integer_units", {})
    if (not isinstance(proof, dict) or not proof.keys() <= units.keys() - shifts.keys()
            or any(type(u) is not int or not 4 <= u <= 2048 or u & (u-1) for u in proof.values())):
        refuse("Check the recorded integer units and regenerate the analysis script.")
    reused = set(shifts) | set(units)
    options = p.get("model_options", {})
    survey = options.get("survey_design", {})
    roles = [p.get("cluster"), p.get("time"), (p.get("weights") or {}).get("column"), options.get("time_order"),
             survey.get("survey_strata_col"), survey.get("survey_psu_col"), survey.get("survey_fpc_col")]
    if used := reused.intersection(roles):
        refuse("Use separate columns for design roles before rescaling " + ", ".join(sorted(used)))
    return dict(sorted(shifts.items())), dict(sorted(units.items()))


def _check_integers(ctx, lines, name, unit, index):
    if ctx.language == "r":
        from .exact_numeric import r_float_parser

        lines += r_float_parser(ctx)
        col = f"wb_frame[[{literal(name,'r')}]]"
        lines += [f"wb_digits <- trimws(as.character({col}))", "wb_keep <- !is.na(wb_digits)",
                  "wb_digits <- wb_digits[wb_keep]", "wb_number <- wb_parse_float(wb_digits)",
                  f"wb_steps <- wb_number / {unit}",
                  'stopifnot(length(wb_number) > 0, all(is.finite(wb_number)), all(sprintf("%.0f", wb_number) == wb_digits),',
                  '          all(wb_steps == trunc(wb_steps)), max(abs(wb_steps)) < 2^53, diff(range(wb_steps)) < 2^53)',
                  f"{col} <- rep(NA_real_, length(wb_keep))", f"{col}[wb_keep] <- wb_number"]
    elif ctx.language == "stata":
        raw = f"`wb_digits{index}'"
        lines += [f"tempvar wb_digits{index}", f"rename {name} {raw}", f"generate double {name} = real({raw})",
                  f'assert !missing({name}) & strtrim(string({name}, "%24.0f")) == strtrim({raw}) if !missing({raw})',
                  f"assert abs({name}/{unit}) < 2^53 & mod({name},{unit}) == 0 if !missing({name})",
                  f"quietly summarize {name}, meanonly", f"assert r(N) > 0 & (r(max)-r(min))/{unit} < 2^53"]
    else:
        import inspect

        if "exact_contrast_unit" not in ctx.helpers:
            ctx.helpers.add("exact_contrast_unit")
            lines += inspect.getsource(exact_contrast_unit).splitlines()
        lines += [f"wb_raw = wb_frame[{name!r}]",
                  "if (not pd.api.types.is_integer_dtype(wb_raw) or not wb_raw.notna().any() or",
                  f"        exact_contrast_unit(wb_raw, int(wb_raw.min()), int(wb_raw.max())) != {unit}):",
                  f"    raise ValueError('Check integer precision for {name} before fitting.')"]
    ctx.checked_integers.add(name)


def prepare_coordinates(p, ctx, lines):
    shifts, units = checked_coordinates(p)
    if not shifts and not units:
        return ""
    language = ctx.language
    proofs = p["linear_coordinates"].get("integer_units", {})
    for index, (name, unit) in enumerate(sorted(proofs.items())):
        _check_integers(ctx, lines, name, unit, index)
    names = list(dict.fromkeys([*shifts,*units]))
    y = p["y"]
    level = literal(shifts.get(y, 0), language)
    offsets = {k:v for k,v in shifts.items() if k != y}
    if language == "python":
        lines.append(f"wb_complete = wb_frame[{[y,*p['x']]!r}].notna().all(axis=1)")
        for name in names:
            shift = shifts.get(name, 0)
            unit = units.get(name, 1)
            if name in proofs:
                lines.append(f"wb_frame[{name!r}] = wb_frame[{name!r}].astype(float) / {unit!r}")
                continue
            lines += [f"wb_raw = wb_frame.loc[wb_complete, {name!r}]",
                      "if pd.api.types.is_integer_dtype(wb_raw) and isinstance(" + repr(shift) + ", int):",
                      "    wb_low = int(wb_raw.min())",
                      f"    wb_delta = (wb_raw - wb_low).to_numpy(dtype=np.int64) + (wb_low - ({shift!r}))",
                      "else:",
                      f"    wb_delta = wb_raw.to_numpy(dtype=float) - ({shift!r})",
                      f"wb_frame[{name!r}] = pd.Series(wb_delta / {unit!r}, index=wb_raw.index)"]
        return f", shifts={offsets!r}, units={units!r}, level={level}"
    if language == "r":
        for name in names:
            col = f"wb_frame[[{literal(name,language)}]]"
            lines.append(f"{col} <- (as.numeric({col}) - ({shifts.get(name,0)!r})) / {units.get(name,1)!r}")
        return f", shifts={literal(offsets,language)}, units={literal(units,language)}, level={level}"
    for i, name in enumerate(names):
        lines += [f"tempvar wb_raw{i}",f"clonevar `wb_raw{i}' = {name}",f"recast double {name}",
                  f"replace {name} = ({name} - ({shifts.get(name,0)!r})) / {units.get(name,1)!r}"]
    return "quietly "


def repost_coordinates(p, lines):
    shifts, units = checked_coordinates(p)
    names = list(dict.fromkeys([*shifts,*units]))
    y = p["y"]
    lines += ["matrix wb_b = e(b)", "matrix wb_M = I(colsof(wb_b))", 'local wb_const = colnumb(wb_b, "_cons")',
              "local wb_names : colnames wb_b"]
    for i, name in enumerate(names):
        lines.append(f"replace {name} = `wb_raw{i}'")
        if name != y:
            unit = units.get(name,1)
            lines += [f'local wb_param = colnumb(wb_b,"{name}")',
                      f"matrix wb_M[`wb_param',`wb_param'] = 1 / {unit!r}",
                      f"matrix wb_M[`wb_const',`wb_param'] = -({shifts.get(name,0)!r}) / {unit!r}"]
    lines += ["matrix wb_beta = wb_b*wb_M'",
              f"matrix wb_beta[1,`wb_const'] = wb_beta[1,`wb_const'] + ({shifts.get(y,0)!r})",
              "matrix wb_V = wb_M*e(V)*wb_M'", "matrix colnames wb_beta = `wb_names'",
              "matrix rownames wb_V = `wb_names'", "matrix colnames wb_V = `wb_names'",
              "wb_repost wb_beta wb_V", "ereturn display"]


_RESTORE = {
    "python": (", shifts=None, units=None, level=0", "fit.model.exog", """    design = fit.model.exog
    if shifts is not None:
        from fractions import Fraction
        pos = names.index("Intercept")
        unit = np.asarray([units.get(n,1.) for n in names])
        origin = [shifts.get(n,0) for n in names]
        transform = np.diag(1 / unit)
        transform[pos] -= np.asarray(origin, dtype=float) / unit
        beta = beta / unit
        beta[pos] = float(Fraction(level) + Fraction(float(beta[pos])) -
                          sum(Fraction(o)*Fraction(float(b)) for o,b in zip(origin,beta)))
        covariance = transform @ covariance @ transform.T
        design = design * unit + np.asarray(origin,dtype=float)
"""),
    "r": (", shifts=NULL, units=NULL, level=0", "model.matrix(fit)", """  design <- model.matrix(fit)
  if (!is.null(shifts)) {
    unit <- rep(1, length(beta))
    origin <- numeric(length(beta))
    unit[match(names(units),names)] <- unlist(units)
    origin[match(names(shifts),names)] <- unlist(shifts)
    j <- match("Intercept", names)
    transform <- diag(1/unit, nrow=length(unit))
    transform[j,] <- transform[j,] - origin / unit
    beta <- beta / unit
    beta[j] <- sum(level, beta[j], -origin*beta)
    covariance <- transform %*% covariance %*% t(transform)
    design <- sweep(sweep(design,2,unit,"*"),2,origin,"+")
  }
"""),
}


def model_helper(ctx, template):
    arguments, design, restore = _RESTORE[ctx.language]
    if "linear_coordinates" in ctx.helpers:
        design = "design"
    else:
        arguments = restore = ""
    return template.replace("@arguments@", arguments).replace("@design@", design).replace("@restore@", restore)
