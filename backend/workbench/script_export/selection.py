"""Check the selected parent positions and column buffers before continuing a script."""
import hashlib
import inspect
import re

from .syntax import identifier, literal, refuse


def wb_selection_hash(frame, positions, kinds):
    digest = hashlib.sha256(positions.to_numpy(dtype="<f8").tobytes())
    for (name, series), kind in zip(frame.items(), kinds, strict=True):
        missing = series.isna()
        digest.update(missing.to_numpy(dtype="u1").tobytes())
        if kind == "nanoseconds":
            ticks = series.dt.as_unit("ns", round_ok=False).astype("int64")
            digest.update(ticks.mask(missing, 0).to_numpy(dtype="<i8").tobytes())
        elif kind == "text":
            text = series.astype("string").fillna("").str.encode("utf-8")
            digest.update(text.str.len().to_numpy(dtype="<i4").tobytes())
            digest.update(b"".join(text))
        else:
            if kind in ("instant", "datetime", "date"):
                if kind == "date":
                    series = series.astype("datetime64[us]")
                ticks = series.dt.as_unit("us", round_ok=False).astype("int64")
                if (ticks[~missing].abs() > 2**53).any():
                    raise ValueError(f"Selection on {name} exceeds exact microseconds. Convert it to text.")
                series = ticks.mask(missing, 0)
            values = series.to_numpy(dtype="<f8", na_value=0, copy=True)
            values[values == 0] = 0
            digest.update(values.tobytes())
    return digest.hexdigest()


R_CLOCK = r'''wb_clock <- function(x) {
  if (inherits(x, "Date")) return(as.double(x)*86400000000)
  if (inherits(x, "POSIXt")) return(round(as.double(x)*1000000))
  if (!is.character(x)) stop("Expected a date or time in selection")
  text <- sub("T", " ", x, fixed=TRUE)
  text <- sub("Z$", "+0000", text)
  text <- sub("([+-][0-9]{2}):([0-9]{2})$", "\\1\\2", text)
  timed <- grepl(" ", text)
  offset <- grepl("[+-][0-9]{4}$", text)
  result <- rep(NA_real_, length(text))
  for (fmt in c("%Y-%m-%d", "%Y-%m-%d %H:%M:%OS", "%Y-%m-%d %H:%M:%OS%z")) {
    use <- !is.na(text) & if (fmt=="%Y-%m-%d") !timed else if (endsWith(fmt,"%z")) offset else timed & !offset
    if (any(use)) result[use] <- as.double(as.POSIXct(text[use], format=fmt, tz="UTC"))
  }
  if (any(is.na(result) != is.na(x))) stop("Invalid selection time")
  round(result*1000000)
}'''


R_SELECTION = r'''wb_selection <- function(d, positions, kinds, expected) {
  tmp <- tempfile()
  on.exit(unlink(tmp))
  con <- file(tmp, "wb")
  tryCatch({
    writeBin(as.double(positions), con, endian="little")
    stopifnot(ncol(d)==length(kinds))
    for (j in seq_along(kinds)) {
      x <- d[[j]]
      missing <- is.na(x)
      writeBin(as.raw(missing), con)
      if (kinds[j]=="text") {
        text <- enc2utf8(as.character(x))
        text[missing] <- ""
        writeBin(nchar(text, type="bytes"), con, size=4, endian="little")
        writeBin(charToRaw(paste0(text,collapse="")), con)
      } else {
        nums <- if (kinds[j]=="number") as.double(x) else wb_clock(x)
        if (any(is.na(nums) != missing)) stop("Invalid numeric selection")
        nums[missing | nums==0] <- 0
        writeBin(nums, con, size=8, endian="little")
      }
    }
  }, finally=close(con))
  hash <- system2("shasum", c("-a", "256", shQuote(tmp)), stdout=TRUE)
  if (length(hash)!=1L || substr(hash,1,64)!=expected) stop("Recorded selection differs in rows or values")
}'''


def r_clock(ctx):
    if "selection_clock" in ctx.helpers:
        return []
    ctx.helpers.add("selection_clock")
    return R_CLOCK.splitlines()


def begin_selection(receipt, target, ctx):
    if not receipt:
        return []
    marker = identifier(receipt["marker"])
    lines = []
    for name, declaration in receipt["dates"].items():
        if declaration["unit"] not in {"us", "ns"} or (declaration["unit"] == "ns" and ctx.language != "python"):
            refuse(f"Selection on {name!r} requires nanosecond precision. Export Python or convert the time to text.")
        if ctx.language == "python" and declaration["kind"] != "date":
            zone = declaration["zone"]
            adjust = f".dt.tz_convert({zone!r})" if zone else ""
            column = f"{target}[{name!r}]"
            lines.append(f'{column} = pd.to_datetime({column}, utc={bool(zone)}, format="mixed"){adjust}')
        if ctx.language == "stata":
            col = identifier(name)
            lines += [f"capture confirm string variable {col}", "if !_rc {", "    tempvar wb_clock",
                      f'    generate double `wb_clock\' = cond(strlen({col})==10, cofd(date({col},"YMD")), clock({col},"YMDhms"))',
                      f'    assert !missing(`wb_clock\') if !missing({col})', "    format `wb_clock' %tc",
                      f"    order `wb_clock' , before({col})", f"    drop {col}", f"    rename `wb_clock' {col}", "}"]
    if ctx.language == "stata":
        return lines + [f"generate double {marker} = _n"]
    if ctx.language == "r":
        return r_clock(ctx) + [f'{target}[[{literal(marker,"r")}]] <- seq_len(nrow({target}))']
    return lines + [f'{target}[{marker!r}] = np.arange(1, len({target})+1)']


def verify_selection(receipt, target, ctx):
    if not receipt:
        return []
    marker = identifier(receipt["marker"])
    expected, kinds = receipt["sha256"], list(receipt["kinds"])
    if not re.fullmatch("[a-f0-9]{64}", expected) or any(
            k not in ("number", "text", "date", "datetime", "instant", "nanoseconds") for k in kinds):
        refuse("Invalid recorded selection")
    define = "selection" not in ctx.helpers
    ctx.helpers.add("selection")
    if ctx.language == "python":
        lines = inspect.getsource(wb_selection_hash).splitlines() if define else []
        return lines + [f'wb_positions = {target}.pop({marker!r})',
                        f'if wb_selection_hash({target}, wb_positions, {kinds!r}) != {expected!r}:',
                        '    raise ValueError("Recorded selection differs in rows or values")']
    if ctx.language == "r":
        lines = R_SELECTION.splitlines() if define else []
        pos = f'{target}[[{literal(marker,"r")}]]'
        return lines + [f'wb_positions <- {pos}', f'{pos} <- NULL',
                        f'wb_selection({target}, wb_positions, {literal(kinds,"r")}, "{expected}")']
    return stata_selection(marker, expected, kinds, define)


def time_filter(lines, column, name, value, declaration, ctx):
    if declaration is None or value is None:
        return column, value
    keys = declaration["keys"]
    converted = [keys[v] for v in value] if isinstance(value, list) else keys[value]
    if ctx.language == "r":
        return f"wb_clock({column})", converted
    if ctx.language == "python":
        unit = declaration["unit"]
        return (f'pd.to_datetime({column}).dt.as_unit("{unit}", round_ok=False).astype("int64")'
                f'.astype("Int64").where({column}.notna())'), converted
    fmt = f'wb_units_{ctx.index}'
    lines += [f'local {fmt} : format {column}', f'if !inlist(substr("`{fmt}\'",1,3),"%td","%tc") {{',
              f'    display as error "Check date units for {identifier(name)} before selecting rows"', '    exit 9', '}']
    return f'cond(substr("`{fmt}\'",1,3)=="%td",({column}-3653)*86400000000,round(({column}-315619200000)*1000))', converted


STATA_SELECTION = r'''mata:
void wb_selection(string scalar path, string scalar marker, string scalar kinds) {
    real scalar fh, j
    real colvector x, miss
    string rowvector types
    string colvector text
    string scalar format
    transmorphic scalar io
    types = tokens(kinds)
    assert(st_varindex(marker)==st_nvar() & cols(types)==st_nvar()-1)
    fh = fopen(path,"w")
    io = bufio()
    bufbyteorder(io,2)
    fbufput(io,fh,"%8z",st_data(.,marker))
    for (j=1;j<=cols(types);j++) {
        if (types[j]=="text") {
            text = st_sdata(.,j)
            fbufput(io,fh,"%1bu",text:=="")
            fbufput(io,fh,"%4bu",strlen(text))
            fwrite(fh,invtokens(text',""))
        }
        else {
            x = st_data(.,j)
            miss = x:>=.
            if (types[j]!="number") {
                format = substr(st_varformat(j),1,3)
                assert(format=="%tc" | format=="%td")
                if (format=="%td") x = (x:-3653):*86400000000
                else x = round((x:-315619200000):*1000)
            }
            fbufput(io,fh,"%1bu",miss)
            x[selectindex(miss:|(x:==0))] = J(sum(miss:|(x:==0)),1,0)
            fbufput(io,fh,"%8z",x)
        }
    }
    fclose(fh)
}
end'''


def stata_selection(marker, expected, kinds, define):
    lines = STATA_SELECTION.splitlines() if define else []
    return lines + ['tempfile wb_selection_bytes',
                    f'mata: wb_selection(st_local("wb_selection_bytes"), "{marker}", "{" ".join(kinds)}")',
                    f'wb_sha "`wb_selection_bytes\'" "{expected}"', f'drop {marker}']
