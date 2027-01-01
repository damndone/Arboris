"""Native double parsing without a decimal display roundtrip."""

R_FLOAT_PARSER = r'''# Native double parser
wb_parse_float <- function(text) {
  text <- gsub("_", "", text, fixed=TRUE)
  text <- sub("^\\+", "", text)
  text <- sub("^\\.", "0.", text)
  text <- sub("^-\\.", "-0.", text)
  text <- sub("^(-?)0+(?=[0-9])", "\\1", text, perl=TRUE)
  text <- sub("\\.$", ".0", text)
  text <- sub("\\.([eE])", ".0\\1", text)
  jsonlite::fromJSON(paste0("[", paste(text, collapse=","), "]"))
}
# End native double parser'''

R_CSV_PRECISION = r'''# Native CSV double precision
wb_csv_precision <- function(frame, name, options=list()) {
  columns <- which(vapply(frame, is.double, logical(1)))
  if (!length(columns)) return(frame)
  raw <- do.call(read.csv, c(list(file=file.path(base,name), check.names=FALSE,
    stringsAsFactors=FALSE, blank.lines.skip=FALSE, na.strings=c("", "NA"),
    colClasses="character"), options))
  stopifnot(identical(dim(raw), dim(frame)), identical(names(raw), names(frame)))
  for (column in columns) {
    rows <- which(!is.na(frame[[column]]))
    if (!length(rows)) next
    token <- trimws(raw[[column]][rows])
    valid <- grepl("^[+-]?(?:[0-9]+(?:\\.[0-9]*)?|\\.[0-9]+)(?:[eE][+-]?[0-9]+)?$", token, perl=TRUE)
    nonfinite <- tolower(token) %in% c("inf", "+inf", "-inf", "infinity", "+infinity", "-infinity")
    if (any(!valid & !nonfinite)) stop("CSV numeric token cannot be reproduced exactly")
    if (any(valid)) frame[[column]][rows[valid]] <- wb_parse_float(token[valid])
  }
  frame
}
# End native CSV double precision'''


def r_float_parser(ctx):
    ctx.packages.add('jsonlite')
    if 'exact_float_parser' in ctx.helpers:
        return []
    ctx.helpers.add('exact_float_parser')
    return R_FLOAT_PARSER.splitlines()


PYTHON_INTEGER_COLUMNS = '''def wb_inexact(part):
    dt = getattr(part.dtype, "numpy_dtype", part.dtype)
    if not isinstance(dt, np.dtype) or dt.kind not in "iu" or dt.itemsize < 8:
        return False
    values = part.to_numpy(dtype=dt, na_value=0)
    decimals = values.astype("float64")
    return (decimals >= np.iinfo(dt).max + 1).any() or (decimals.astype(dt) != values).any()

def wb_whole(*parts):
    if not any(wb_inexact(part) for part in parts):
        return parts
    if not all(part.dtype.kind in "iuf" for part in parts):
        return parts
    kinds = {part.dtype.kind for part in parts}
    if len(kinds) == 1:
        kind = "Int64" if "i" in kinds else "UInt64"
    else:
        present = [part.dropna() for part in parts if part.notna().any()]
        names = ", ".join(dict.fromkeys(str(part.name) for part in parts))
        for part in present:
            if part.dtype.kind == "f" and not (np.isfinite(part) & (part == np.trunc(part))).all():
                raise ValueError(f"Decimals would round integers in {names}. Convert both to text first.")
        low = min(int(part.min()) for part in present)
        high = max(int(part.max()) for part in present)
        kind = "Int64" if low >= -(2**63) and high < 2**63 else "UInt64"
        if kind == "UInt64" and (low < 0 or high >= 2**64):
            raise ValueError(f"No common integer type for {names}. Use text codes instead.")
    return tuple(part.astype(kind) for part in parts)'''


PYTHON_INTEGER_TABLES = '''def wb_whole_tables(left, right, keys=None):
    right = right.copy(deep=False)
    for name in left.columns.union(right.columns, sort=False):
        tables = [frame for frame in (left, right) if name in frame]
        values = [frame[name] for frame in tables]
        if keys is None or name in keys:
            exact = wb_whole(*values)
        else:
            exact = [wb_whole(part)[0] for part in values]
        for frame, original, kept in zip(tables, values, exact):
            if original is not kept:
                frame[name] = kept
    return left, right'''


PYTHON_INTEGER_DIFFERENCE = '''def wb_difference(column, periods):
    if column.dtype.kind == "b":
        raise ValueError(f"Cannot subtract truth values in {column.name}. Recode to numbers first.")
    if column.dtype.kind not in "iu":
        return column.diff(periods)
    native = getattr(column.dtype, "numpy_dtype", column.dtype)
    numbers = column.to_numpy(dtype=native, na_value=0)
    valid = column.notna().to_numpy()
    present = valid[periods:] & valid[:-periods]
    current, previous = numbers[periods:], numbers[:-periods]
    delta = current.astype("int64") - previous.astype("int64")
    if ((current < previous) != (delta < 0))[present].any():
        raise ValueError(f"Difference outside the signed integer range in {column.name}. Rescale first.")
    result = pd.Series(pd.NA, dtype="Int64", index=column.index)
    result.iloc[np.flatnonzero(present) + periods] = delta[present]
    usual = column.iloc[:0].diff(periods).dtype
    if isinstance(usual, np.dtype):
        return result if wb_inexact(result) else result.astype(usual)
    limits = np.iinfo(usual.numpy_dtype)
    return result.astype(usual) if result.dropna().between(limits.min, limits.max).all() else result'''


def python_integer_helpers(ctx, *, difference=False, tables=False):
    lines = []
    for name, source in (("integer_columns", PYTHON_INTEGER_COLUMNS), ("integer_tables", tables and PYTHON_INTEGER_TABLES),
                         ("integer_difference", difference and PYTHON_INTEGER_DIFFERENCE)):
        if source and name not in ctx.helpers:
            lines.extend(source.splitlines())
            ctx.helpers.add(name)
    return lines
