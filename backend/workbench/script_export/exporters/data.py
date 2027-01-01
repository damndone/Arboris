"""Native pandas, base R and Stata data operations."""
from __future__ import annotations
from workbench.contracts.common.envelope import thaw_json
from workbench.cleaning import CODE
from ..exact_numeric import python_integer_helpers
from ..syntax import identifier, literal, refuse
from ..selection import begin_selection, time_filter, verify_selection


def setup(step, ctx):
    p = thaw_json(step.parameters)
    target = ctx.ref(step.step_id)
    source = ctx.ref(step.inputs[0])
    if ctx.language == 'stata':
        lines = [f'frame copy {source} {target}', f'frame change {target}']
    else:
        lines = [ctx.assign(step.step_id, source + ('.copy()' if ctx.language == 'python' else ''))]
    return p, target, lines


def column(target, name, language):
    identifier(name)
    return f'{target}[{literal(name,language)}]' if language == 'python' else (f'{target}[[{literal(name,language)}]]' if language == 'r' else name)


def filter_expr(series, op, value, l, *, typed_read=False):
    def target(v):
        raw = literal(v, l)
        return f"wb_target({series}, {raw})" if typed_read else raw
    if op == 'is_missing': return {'python':f'{series}.isna()', 'r':f'is.na({series})', 'stata':f'missing({series})'}[l]
    missing = {'python':f'{series}.notna()', 'r':f'!is.na({series})', 'stata':f'!missing({series})'}[l]
    if op == 'not_missing': return missing
    val = target(value) if op not in {'between','in','not_in'} else None
    symbols = {'eq':'==','ne':'!=','gt':'>','ge':'>=','lt':'<','le':'<='}
    if op in symbols:
        test = f'({series} {symbols[op]} {val})'
    elif op == 'between':
        low,high = (target(v) for v in value)
        test = f'(({series} >= {low}) & ({series} <= {high}))'
    elif op in {'in','not_in'}:
        if not value: refuse('Membership filter needs at least one value')
        if l == 'python' and any(isinstance(v,str) for v in value): test = '(' + ' | '.join(f'({series} == {literal(v,l)})' for v in value) + ')'
        elif l == 'python': test = f'{series}.isin({literal(value,l)})'
        elif l == 'r': test = f'({series} %in% {target(value)})'
        else: test = '(' + ' | '.join(f'{series} == {literal(v,l)}' for v in value) + ')'
        if op == 'not_in': test = ('~' if l == 'python' else '!') + test
    else: refuse('Unknown filter operator')
    return f'({missing} & {test})'


def subset(step,ctx):
    p,d,lines = setup(step,ctx); l=ctx.language
    if p.get('columns') is not None and not p['columns']: refuse('subset.columns must be a non-empty list')
    columns = [identifier(c) for c in p['columns']] if p.get('columns') is not None else None
    filters = list(p.get('filters') or []) + [{'column':k,'op':'eq','value':v} for k,v in p.get('equals',{}).items()]
    receipt = step.expected.get("selection")
    lines += begin_selection(receipt, d, ctx)
    if receipt and columns is not None:
        columns.append(receipt["marker"])
    fallback = l == "r" and not receipt and "typed_source" in ctx.helpers
    if fallback and "typed_targets" not in ctx.helpers:
        ctx.helpers.add("typed_targets")
        lines += ['wb_target <- function(x, value) {',
                  '  if (!is.character(value)) return(value)',
                  '  if (inherits(x,"Date")) return(as.Date(value))',
                  '  if (!inherits(x,"POSIXt")) return(value)',
                  '  zone <- attr(x, "tzone")',
                  '  as.POSIXct(value, tz=if (length(zone) && nzchar(zone[1])) zone[1] else "UTC")', '}']
    for f in filters:
        name = f["column"]
        observed, value = time_filter(lines, column(d,name,l), name, f.get("value"),
                                      (receipt or {}).get("dates", {}).get(name), ctx)
        expression = filter_expr(observed, f["op"], value, l, typed_read=fallback)
        lines.append(f'{d} = {d}.loc[{expression}].copy()' if l=='python' else (f'{d} <- {d}[which({expression}), , drop=FALSE]' if l=='r' else f'keep if {expression}'))
    if columns is None: pass
    elif l=='python': lines.append(f'{d} = {d}.loc[:, {columns!r}]')
    elif l=='r': lines.append(f'{d} <- {d}[, {literal(columns,l)}, drop=FALSE]')
    else: lines += ['keep ' + ' '.join(columns), 'order ' + ' '.join(columns)]
    if p.get('row_indices') is not None:
        ids=p['row_indices']
        if any(type(i) is not int or i<0 for i in ids): refuse('Invalid row indices')
        if l=='python': lines.append(f'{d} = {d}.iloc[{ids!r}].copy()')
        elif l=='r': lines.append(f'{d} <- {d}[{literal([i+1 for i in ids],l)},,drop=FALSE]')
        else:
            lines += ['tempvar wb_index', 'generate long `wb_index\' = .']
            lines += [f'replace `wb_index\' = {i} in {value+1}' for i,value in enumerate(ids)]
            lines += ['keep if !missing(`wb_index\')','sort `wb_index\'','drop `wb_index\'']
    span=p.get('row_index_range',p.get('row_range'))
    if span is not None:
        start,stop=(span['start'],span['stop']) if isinstance(span,dict) else span
        if type(start) is not int or type(stop) is not int or start<0 or stop<start: refuse('Invalid row range')
        if l=='python': lines.append(f'{d} = {d}.iloc[{start}:{stop}].copy()')
        elif l=='r': lines.append(f'{d} <- {d}[seq_len(nrow({d}))>{start} & seq_len(nrow({d}))<={stop},,drop=FALSE]')
        else: lines.append(f'keep if _n > {start} & _n <= {stop}')
    if p.get('exclude_row_indices') is not None:
        ids=p['exclude_row_indices']
        if not ids or any(type(i) is not int or i<0 for i in ids) or len(set(ids))!=len(ids): refuse('Invalid excluded row indices')
        if l=='python': lines.append(f'{d} = {d}.drop({d}.index[{sorted(ids)!r}]).copy()')
        elif l=='r': lines.append(f'{d} <- {d}[-{literal(sorted(i+1 for i in ids),l)},,drop=FALSE]')
        # Highest position first, so each drop leaves the remaining positions unchanged.
        else: lines += [f'drop in {i+1}' for i in sorted(ids, reverse=True)]
    if l=='python': lines.append(f'{d} = {d}.reset_index(drop=True)')
    return lines + verify_selection(receipt, d, ctx)


def _recoded_type(o,l):
    """The product's rule: numeric when every value reads as a number and none is a code such as 007."""
    if l=='python':
        return [f'wb_number = pd.to_numeric({o}, errors="coerce")',
                f'wb_text = pd.Series([v for v in {o}.dropna() if isinstance(v, str)], dtype="str")',
                f'{o} = {o}.astype("string") if wb_text.str.strip().str.fullmatch({CODE!r}).any() or wb_number.notna().sum() < {o}.notna().sum() else wb_number']
    pattern = '^(' + CODE.replace('(?:','(').replace('\\d','[0-9]') + ')$'
    return [f'if (is.character({o})) {{', f'  wb_text <- trimws({o}[!is.na({o})])',
            f'  if (!any(grepl({literal(pattern,l)}, wb_text)) && !anyNA(suppressWarnings(as.numeric(wb_text)))) {o} <- as.numeric({o})', '}']


def _recode_types(step, parameters):
    from collections.abc import Mapping
    from workbench.data_v2.rows import recode_source_type
    if step.expected.get("operation_version", "v1") == "v1":
        return None, None
    inputs, outputs = step.expected.get("input_types"), step.expected.get("output_types")
    if not isinstance(inputs, Mapping) or not isinstance(outputs, Mapping):
        refuse("Recode needs the types of its recorded input and output. Export the completed analysis again.")
    source, target = inputs.get(parameters["column"]), outputs.get(parameters["output"])
    if not isinstance(source, str) or target not in ("int64", "Int64", "uint64", "UInt64", "float64", "string"):
        refuse("Unknown recode types. Check the original dataset and export the completed analysis again.")
    try:
        return recode_source_type(source), target
    except TypeError:
        refuse(f"Cannot recode {parameters['column']} with type {source}. Convert the column to numbers or text first.")


def _recode_condition(series, origin, language, dtype, ctx, name):
    from workbench.data_v2.rows import inward_bounds, truth_origin
    from workbench.data_v2 import is_wide
    if origin in ("missing", "else"):
        return filter_expr(series, "is_missing" if origin == "missing" else "not_missing", None, language)
    if dtype in ("truth", "text"):
        if isinstance(origin, dict):
            refuse(f"A range needs a numeric column. Convert {name} first.")
        return filter_expr(series, "eq", str(truth_origin(origin) if dtype == "truth" else origin), language)
    bounds = (origin["low"], origin["high"]) if isinstance(origin, dict) else (origin, origin)
    if dtype is not None:
        if any(isinstance(bound, str) for bound in bounds):
            refuse(f"Recode needs numeric bounds for {name}. Check the input types.")
        low, high = inward_bounds(dtype, *bounds)
        if low > high:
            return {"python": f"({series}.notna() & False)", "stata": "0", "r": "FALSE"}[language]
        if language != "python" and (is_wide(low) or is_wide(high)):
            ctx.refuse_inexact([name])
        bounds = low, high
    if bounds[0] == bounds[1]:
        return filter_expr(series, "eq", bounds[0], language)
    return filter_expr(series, "between", bounds, language)


def _recode_truth(series, language, lines):
    if language == "python":
        return f'{series}.astype("string")'
    if language == "r":
        lines.append(f'wb_truth <- ifelse(as.logical({series}), "True", "False")')
        return "wb_truth"
    lines.extend([
        "tempvar wb_truth", f"local wb_type : type {series}",
        'if substr("`wb_type\'",1,3) == "str" {',
        f'    assert inlist(lower({series}), "true", "false", "1", "0") if !missing({series})',
        f'    generate str5 `wb_truth\' = cond(inlist(lower({series}), "true", "1"), "True", "False") if !missing({series})',
        "}","else {",
        f'    assert inlist({series}, 0, 1) if !missing({series})',
        f'    generate str5 `wb_truth\' = cond({series}, "True", "False") if !missing({series})',
        "}",
    ])
    return "`wb_truth'"


def _recode_assignment(value, source, kind, target, language, name):
    copying = value == "copy"
    if language == "python":
        return source if copying else literal(value, language)
    if target == "string":
        if not copying:
            if value is None:
                return '""' if language == "stata" else "NA_character_"
            return literal(str(value), language)
        if kind in ("truth", "text"):
            return source
        if kind.kind == "f":
            refuse(f"Cannot preserve the recorded spelling of decimals copied from {name}. Export Python or convert the column to text first.")
        if language == "stata":
            return f'cond(missing({source}), "", strtrim(string({source}, "%21.0f")))'
        return f'ifelse(is.na({source}), NA_character_, sprintf("%.0f", {source}))'
    expression = source if copying else literal(value, language)
    if (copying and kind == "text") or (not copying and isinstance(value, str)):
        return f"as.numeric({expression})" if language == "r" else f"real({expression})"
    return expression


def recode(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language
    s=column(d,p['column'],l);o=column(d,p['output'],l)
    kind, target = _recode_types(step, p)
    if kind == "truth":
        s = _recode_truth(s, l, lines)
    targets = [rule['to'] for rule in p['rules'] if rule['to'] not in {'copy'}] if all(not isinstance(rule['to'],dict) for rule in p['rules']) else []
    string=any(isinstance(v,str) for v in targets)
    text=string or any(rule['to']=='copy' for rule in p['rules'])
    whole='.map(lambda v: str(v) if isinstance(v, int) else v)' if string else ''
    if target:
        string = target == "string"
        whole = '.astype("string")' if string else '.to_numpy(dtype=object)'
    if l=='python': lines += [f'{o} = pd.Series(None, index={d}.index, dtype=object)', f'wb_assigned = pd.Series(False, index={d}.index)']
    elif l=='r': lines += [f'{o} <- {"NA_character_" if string else "NA_real_"}', f'wb_assigned <- rep(FALSE, nrow({d}))']
    else:
        empty = '""' if string else '.'
        lines += ['tempvar wb_assigned', 'generate byte `wb_assigned\' = 0',f'generate {"strL" if string else "double"} {o} = {empty}']
    assigned={'python':'wb_assigned','r':'wb_assigned','stata':"`wb_assigned'"}[l]
    for rule in p['rules']:
        origin=rule['from'];to=rule['to']
        expression = _recode_condition(s, origin, l, kind, ctx, p["column"])
        mask=f'({"~" if l=="python" else "!"}{assigned}) & ({expression})'
        value = (_recode_assignment(to, s, kind, target, l, p["column"]) if target
                 else s if to == "copy" else literal(to,l))
        if l=='python': lines += [f'wb_mask = ({mask}).fillna(False)',f'{d}.loc[wb_mask, {p["output"]!r}] = {s}[wb_mask]{whole}' if to=='copy' else f'{d}.loc[wb_mask, {p["output"]!r}] = {value}', 'wb_assigned |= wb_mask']
        elif l=='r': lines += [f'wb_mask <- which({mask})',f'{o}[wb_mask] <- {value + "[wb_mask]" if to=="copy" else value}', 'wb_assigned[wb_mask] <- TRUE']
        else: lines += [f'replace {o} = {value} if {mask}',f'replace {assigned} = 1 if {mask}']
    nonmissing=filter_expr(s,'not_missing',None,l)
    if l=='python':
        lines.append(f'assert (wb_assigned | ~({nonmissing})).all(), "Unmatched recode values"')
        if target:
            convert = "" if string else f'.str.strip().astype({target!r})'
            lines.append(f'{o} = {o}.astype("string"){convert}')
        else:
            lines += _recoded_type(o,l) if text else [f'{o} = pd.to_numeric({o}, errors="raise")']
    elif l=='r':
        lines.append(f'stopifnot(all(wb_assigned | !({nonmissing})))')
        if not target and text:
            lines += _recoded_type(o,l)
    else:
        lines += [f'assert {assigned} | !({nonmissing})','drop `wb_assigned\'']
        if kind == "truth":
            lines.append(f"drop {s}")
    return lines


def rename(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language
    for a,b in p['mapping'].items(): identifier(a);identifier(b)
    if l=='python':lines.append(f'{d} = {d}.rename(columns={p["mapping"]!r})')
    elif l=='r':lines.append(f'names({d})[match({literal(list(p["mapping"]),l)}, names({d}))] <- {literal(list(p["mapping"].values()),l)}')
    else:lines.append('rename ('+' '.join(p['mapping'])+') ('+' '.join(p['mapping'].values())+')')
    return lines


def _grouped_fill(parameters, target, language):
    from ...data_operation_registry import get_data_operation

    try:
        get_data_operation("fill_missing").validate(parameters)
    except ValueError as exc:
        refuse(str(exc))
    keys = [identifier(key) for key in parameters["group_by"]]
    if language == "python":
        lines = [f"if {target}[{keys!r}].isna().any().any(): raise ValueError('Missing group key')"]
    elif language == "r":
        lines = [f"wb_keys <- {target}[, {literal(keys, language)}, drop=FALSE]",
                 "stopifnot(!anyNA(wb_keys))",
                 "wb_ids <- do.call(paste, unname(lapply(wb_keys, function(k) match(k, unique(k)))))"]
    else:
        lines = [f"assert !missing({key})" for key in keys]
        lines.extend(["tempvar wb_order", "generate long `wb_order' = _n"])
    for item in parameters["strategies"]:
        name, method = identifier(item["column"]), item["strategy"]
        series = column(target, name, language)
        if language == "python":
            reducer = "lambda x: x.mode(dropna=True).iloc[0]" if method == "mode" else repr(method)
            lines.extend([
                f"wb_groups = {target}.groupby({keys!r}, observed=True, sort=False, dropna=False)[{name!r}]",
                "if wb_groups.count().eq(0).any(): raise ValueError('Empty group for imputation')",
                f"{series} = {series}.fillna(wb_groups.transform({reducer}))",
                f"if {series}.isna().any(): raise ValueError('Unresolved within-group missing values')",
            ])
        elif language == "r":
            reducer = ("sort(unique(wb_x))[which.max(tabulate(match(wb_x, sort(unique(wb_x)))))]"
                       if method == "mode" else f"{method}(wb_x)")
            lines.extend([
                "for (wb_i in split(seq_along(wb_ids), wb_ids)) {",
                f"  wb_x <- {series}[wb_i]",
                "  wb_missing <- is.na(wb_x)",
                "  wb_x <- wb_x[!wb_missing]",
                "  if (!length(wb_x)) stop('Empty group for imputation')",
                f"  {series}[wb_i[wb_missing]] <- {reducer}",
                "}",
                f"stopifnot(!anyNA({series}))",
            ])
        else:
            suffix = ", minmode" if method == "mode" else ""
            kind = "" if method == "mode" else "double "
            lines.extend([
                "tempvar wb_value",
                f"bysort {' '.join(keys)}: egen {kind}`wb_value' = {method}({series}){suffix}",
                "assert !missing(`wb_value')",
                f"replace {series} = `wb_value' if missing({series})",
                "drop `wb_value'",
            ])
    if language == "stata":
        lines.extend(["sort `wb_order'", "drop `wb_order'"])
    elif language == "python":
        lines.append(f"{target} = {target}.reset_index(drop=True)")
    return lines


def fill_missing(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language
    if "group_by" in p:
        return lines + _grouped_fill(p, d, l)
    for item in p['strategies']:
        s=column(d,item['column'],l);kind=item['strategy']
        if kind=='drop_rows':
            lines.append(f'{d} = {d}.dropna(subset={[item["column"]]!r})' if l=='python' else (f'{d} <- {d}[!is.na({s}),,drop=FALSE]' if l=='r' else f'drop if missing({s})'));continue
        if kind=='constant':value=literal(item['value'],l)
        elif kind in {'mean','median'}:
            if l=='python':value=f'{s}.{kind}()'
            elif l=='r':value=f'{kind}({s}, na.rm=TRUE)'
            else:lines.append(f'quietly summarize {s}, detail');value='r(mean)' if kind=='mean' else 'r(p50)'
        elif kind=='mode':
            if l=='python':value=f'{s}.mode(dropna=True).iloc[0]'
            elif l=='r':value=f'sort(unique({s}[!is.na({s})]))[which.max(tabulate(match({s}, sort(unique({s}[!is.na({s})])))))]'
            else:
                lines += ['tempvar wb_mode', f'egen `wb_mode\' = mode({s}), minmode'];value="`wb_mode'"
        else:refuse('Unsupported missing strategy')
        if l=='python':lines.append(f'{s} = {s}.fillna({value})')
        elif l=='r':lines.append(f'{s}[is.na({s})] <- {value}')
        else:
            lines.append(f'replace {s} = {value} if missing({s})')
            if kind=='mode':lines.append('drop `wb_mode\'')
    if l=='python':lines.append(f'{d} = {d}.reset_index(drop=True)')
    return lines


def dedupe(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;columns=[identifier(c) for c in p['columns']];keep=p['keep']
    if keep not in {'first','last'}:refuse('Invalid dedupe keep policy')
    if l=='python':lines.append(f'{d} = {d}.drop_duplicates(subset={columns!r}, keep={keep!r}, ignore_index=True)')
    elif l=='r':lines.append(f'{d} <- {d}[!duplicated({d}[, {literal(columns,l)},drop=FALSE], fromLast={literal(keep=="last",l)}),,drop=FALSE]')
    else:lines += ['tempvar wb_order', 'generate long `wb_order\' = _n','sort '+' '.join(columns)+' `wb_order\'', 'by '+' '.join(columns)+f': keep if _n == {"1" if keep=="first" else "_N"}', 'sort `wb_order\'','drop `wb_order\'']
    return lines


def append(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;right=ctx.ref(step.inputs[1])
    if l=='python':
        lines += python_integer_helpers(ctx, tables=True)
        lines.append(f'{d} = pd.concat(wb_whole_tables({d}, {right}), ignore_index=True, sort=False)')
    elif l=='r':
        if p.get('schema_policy','exact')=='union':
            lines += [f'wb_right <- {right}',f'wb_names <- union(names({d}), names(wb_right))',f'for (n in setdiff(wb_names, names({d}))) {d}[[n]] <- NA','for (n in setdiff(wb_names, names(wb_right))) wb_right[[n]] <- NA',f'{d} <- rbind({d}[wb_names], wb_right[wb_names])']
        else:lines.append(f'{d} <- rbind({d}, {right})')
    else:lines += ['tempfile wb_secondary',f'frame {right}: save "`wb_secondary\'", replace','append using "`wb_secondary\'"']
    return lines


def merge(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;right=ctx.ref(step.inputs[1]);keys=[identifier(c) for c in p['keys']];how=p.get('how','left');indicator=p.get('indicator')
    if how not in {'left','right','inner','outer'}:refuse('Invalid merge mode')
    if l=='python':
        lines += python_integer_helpers(ctx, tables=True)
        lines.append(f'{d} = pd.merge(*wb_whole_tables({d}, {right}, {keys!r}), on={keys!r}, how={how!r}, suffixes=("_left","_right"), validate="many_to_one", indicator={indicator or False!r})')
    elif l=='r':
        ctx.packages.add('dplyr')
        function={'left':'left_join','right':'right_join','inner':'inner_join','outer':'full_join'}[how]
        lines += [f'wb_left <- {d}',f'wb_right <- {right}','wb_left$.wb_left_order <- seq_len(nrow(wb_left))','wb_right$.wb_right_order <- seq_len(nrow(wb_right))',f'{d} <- dplyr::{function}(wb_left, wb_right, by={literal(keys,l)}, suffix=c("_left","_right"), relationship="many-to-one", na_matches="na")']
        if how=='outer':lines.append(f'{d} <- {d}[do.call(order, {d}[{literal(keys,l)}]),,drop=FALSE]')
        elif how=='right':lines.append(f'{d} <- {d}[order({d}$.wb_right_order,{d}$.wb_left_order),,drop=FALSE]')
        else:lines.append(f'{d} <- {d}[order({d}$.wb_left_order),,drop=FALSE]')
        if indicator:
            name=identifier('_merge' if indicator is True else indicator)
            lines.append(f'{d}[[{literal(name,l)}]] <- ifelse(is.na({d}$.wb_left_order),"right_only",ifelse(is.na({d}$.wb_right_order),"left_only","both"))')
        lines += [f'{d}$.wb_left_order <- NULL',f'{d}$.wb_right_order <- NULL']
    else:
        keep={'left':'master match','right':'using match','inner':'match','outer':'master using match'}[how]
        lines += [f'frame copy {right} wb_right{ctx.index}', f'frame wb_right{ctx.index}: ds', 'local wb_right_columns `r(varlist)\'', 'ds', 'local wb_left_columns `r(varlist)\'', 'local wb_keys '+ ' '.join(keys), 'local wb_common : list wb_left_columns & wb_right_columns', 'local wb_common : list wb_common - wb_keys', 'foreach c of local wb_common {', '    rename `c\' `c\'_left', f'    frame wb_right{ctx.index}: rename `c\' `c\'_right', '}', 'tempvar wb_order wb_right_order', 'generate long `wb_order\' = _n', f'frame wb_right{ctx.index}: generate long `wb_right_order\' = _n', 'tempfile wb_secondary', f'frame wb_right{ctx.index}: save "`wb_secondary\'", replace', f'merge m:1 {" ".join(keys)} using "`wb_secondary\'", keep({keep})']
        lines.append('sort '+ (' '.join(keys) if how=='outer' else ("`wb_right_order' `wb_order'" if how=='right' else "`wb_order'")))
        lines.append('drop `wb_order\' `wb_right_order\'')
        if indicator:
            name=identifier('_merge' if indicator is True else indicator)
            lines += [f'generate str10 {name}_text = cond(_merge == 1,"left_only",cond(_merge==2,"right_only","both"))','drop _merge',f'rename {name}_text {name}']
        else:lines.append('drop _merge')
    return lines


def aggregate(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;groups=[identifier(c) for c in p['group_by']]
    for item in p['aggregations']:identifier(item['column']);identifier(item['output'])
    if l=='python':
        named=', '.join(f'{item["output"]}=pd.NamedAgg(column={item["column"]!r}, aggfunc={item["func"]!r})' for item in p['aggregations'])
        lines.append(f'{d} = {d}.groupby({groups!r}, dropna=False, sort=False).agg({named}).reset_index()')
    elif l=='r':
        ctx.packages.add('dplyr')
        functions={'std':'sd','count':'sum'}
        terms=[]
        for item in p['aggregations']:
            s=identifier(item['column']);fun=item['func'];out=identifier(item['output'])
            expr=f'sum(!is.na({s}))' if fun=='count' else f'{functions.get(fun,fun)}({s}, na.rm=TRUE)'
            if fun in {'min','max'}:expr=f'if (all(is.na({s}))) NA_real_ else {expr}'
            terms.append(out+'='+expr)
        lines += [f'{d}$.wb_order <- seq_len(nrow({d}))', f'{d} <- dplyr::group_by({d}, dplyr::across(dplyr::all_of({literal(groups,l)})), .drop=FALSE)', f'{d} <- as.data.frame(dplyr::summarise({d}, .wb_order=min(.wb_order), {", ".join(terms)}, .groups="drop"))', f'{d} <- {d}[order({d}$.wb_order),,drop=FALSE]', f'{d}$.wb_order <- NULL']
    else:
        lines += ['tempvar wb_order wb_group_order','generate long `wb_order\' = _n','bysort '+' '.join(groups)+': egen long `wb_group_order\' = min(`wb_order\')']
        functions={'std':'sd'}
        pieces=[f'({functions.get(item["func"],item["func"])}) {item["output"]}={item["column"]}' for item in p['aggregations']]
        lines += ['collapse '+' '.join(pieces)+' (min) `wb_group_order\', by('+' '.join(groups)+')','sort `wb_group_order\'','drop `wb_group_order\'', 'order '+' '.join(groups+[a['output'] for a in p['aggregations']])]
    return lines


def reshape(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language
    if p['direction']=='wide_to_long':
        ids=[identifier(c) for c in p['id_columns']];values=[identifier(c) for c in p['value_columns']];var=identifier(p.get('var_name','variable'));value=identifier(p.get('value_name','value'))
        if l=='python':
            lines += python_integer_helpers(ctx)
            lines += [f'wb_columns = {values!r}', f'for wb_name, wb_values in zip(wb_columns, wb_whole(*({d}[c] for c in wb_columns))):',
                      f'    {d}[wb_name] = wb_values',
                      f'{d} = {d}.melt(id_vars={ids!r}, value_vars={values!r}, var_name={var!r}, value_name={value!r})']
        elif l=='r':
            lines += [f'{d} <- do.call(rbind, lapply({literal(values,l)}, function(n) {{ z <- {d}[, {literal(ids,l)},drop=FALSE]; z[[{literal(var,l)}]] <- n; z[[{literal(value,l)}]] <- {d}[[n]]; z }}))',f'rownames({d}) <- NULL']
        else:
            lines += ['tempvar wb_order wb_value_order', 'generate long `wb_order\' = _n']
            for i,c in enumerate(values):lines.append(f'rename {c} wb_value{i+1}')
            lines += ['keep '+' '.join(ids)+" `wb_order' wb_value*",'reshape long wb_value, i(`wb_order\') j(`wb_value_order\')',f'generate str32 {var} = ""']
            for i,c in enumerate(values):lines.append(f'replace {var} = "{c}" if `wb_value_order\' == {i+1}')
            lines += [f'rename wb_value {value}','sort `wb_value_order\' `wb_order\'','drop `wb_order\' `wb_value_order\'','order '+' '.join(ids+[var,value])]
    elif p['direction']=='long_to_wide':
        ids=[identifier(c) for c in p['index']];var=identifier(p['columns']);value=identifier(p['values'])
        if l=='python':
            lines += python_integer_helpers(ctx)
            lines += [f'{d}[{value!r}] = wb_whole({d}[{value!r}])[0]',
                      f'{d} = {d}.pivot(index={ids!r}, columns={var!r}, values={value!r}).reset_index()']
        elif l=='r':
            ctx.packages.add('tidyr');lines += [f'{d} <- as.data.frame(tidyr::pivot_wider({d}, id_cols=dplyr::all_of({literal(ids,l)}), names_from={var}, values_from={value}, names_sort=TRUE))',f'{d} <- {d}[do.call(order, {d}[{literal(ids,l)}]),,drop=FALSE]']
        else:
            lines += [f'reshape wide {value}, i({" ".join(ids)}) j({var}) string',f'rename {value}* *','sort '+' '.join(ids)]
    else:refuse('Invalid reshape direction')
    return lines


def lag(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;diff=p.get('difference',0)
    if type(diff) is not int or diff<0:refuse('Invalid difference lag')
    for c in p['columns']:
        s=column(d,c,l)
        if l=='python':
            lines += python_integer_helpers(ctx, difference=bool(diff))
            lines.append(f'wb_base = wb_difference({s}, {diff})' if diff else f'wb_base = wb_whole({s})[0]')
        for lag in p['lags']:
            if type(lag) is not int or lag<1:refuse('Invalid lag period')
            out=column(d,f'{c}_lag{lag}',l)
            if l=='python':lines.append(f'{out} = wb_base.shift({lag})')
            elif l=='r':lines += [f'wb_base <- {s}' + (f' - c(rep(NA, min({diff},length({s}))), head({s}, -{diff}))' if diff else ''),f'{out} <- c(rep(NA, min({lag},length(wb_base))), head(wb_base, -{lag}))']
            else:lines.append(f'generate double {out} = {s}[_n-{lag}]' + (f' - {s}[_n-{lag+diff}]' if diff else ''))
    return lines



def row_index(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;start=p.get('start',1)
    if type(start) is not int:refuse('Invalid row_index start')
    out=column(d,p['output'],l)
    if l=='python':lines.append(f'{out} = range({start}, {start} + len({d}))')
    elif l=='r':lines.append(f'{out} <- seq_len(nrow({d})) + {start - 1}')
    else:lines.append(f'generate long {out} = _n + {start - 1}')
    return lines

def tsset(step,ctx):
    p,d,lines=setup(step,ctx);l=ctx.language;t=identifier(p['time_column']);entity=p.get('panel_id_column');columns=([identifier(entity)] if entity else [])
    if l=='python':lines += [f'wb_time = pd.to_datetime({d}[{t!r}], format="mixed", errors="raise")',f'wb_sort_keys = pd.DataFrame({{**{{i:{d}[c] for i,c in enumerate({columns!r})}}, {len(columns)}:wb_time}})',f'wb_order = wb_sort_keys.sort_values({list(range(len(columns)+1))!r}, kind="mergesort").index',f'{d} = {d}.loc[wb_order].reset_index(drop=True)']
    elif l=='r':lines += [f'wb_time <- {d}[[{literal(t,l)}]]',f'if (is.character(wb_time)) wb_time <- as.POSIXct(wb_time, tz="UTC")',f'stopifnot(!anyNA(wb_time))',f'{d} <- {d}[order({", ".join([column(d,c,l) for c in columns]+["wb_time"])}),,drop=FALSE]']
    else:
        lines += ['tempvar wb_time',f'capture confirm string variable {t}',f'if !_rc generate double `wb_time\' = cond(missing(clock({t}, "YMDhms")), clock({t}, "YMD"), clock({t}, "YMDhms"))',f'else generate double `wb_time\' = {t}','assert !missing(`wb_time\')','sort '+' '.join(columns)+" `wb_time'",'drop `wb_time\'']
    return lines
