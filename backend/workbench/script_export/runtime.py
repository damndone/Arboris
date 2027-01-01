"""Language runtimes, local readers and deferred self-checks."""
from __future__ import annotations
import math
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from workbench.script_export.plan import DEFAULT_TOLERANCES
from .syntax import filename, identifier, literal, refuse

PYTHON_PRELUDE = '''import hashlib
import math
from pathlib import Path
import numpy as np
import pandas as pd

data = {}
results = {}
checks = []
base = Path(__file__).resolve().parent

def wb_read(name, digest, fmt, options=None):
    path = base / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise AssertionError('SHA256 mismatch: ' + name)
    if fmt in {'dta', 'sav'}:
        import pyreadstat
        reader = pyreadstat.read_dta if fmt == 'dta' else pyreadstat.read_sav
        kwargs = {'apply_value_formats': False, **(options or {})}
        if fmt == 'sav': kwargs['user_missing'] = True
        frame, _metadata = reader(str(path), **kwargs)
        for column in frame.columns:
            values = frame[column].dropna()
            if frame[column].dtype == object and len(values) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
                frame[column] = pd.to_numeric(frame[column])
        return frame
    readers = {'csv': pd.read_csv,
               'xlsx': pd.read_excel, 'parquet': pd.read_parquet}
    return readers[fmt](path, **(options or {}))

def wb_check(actual, expected, absolute, relative, label):
    if not math.isfinite(float(actual)) or abs(actual-expected) > absolute + relative*abs(expected):
        raise AssertionError(f'{label}: {actual!r} != {expected!r}')
'''

SQLITE_READER = '''def wb_read_sqlite(name, digest, fmt, options):
    import sqlite3
    from contextlib import closing
    path = base / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise AssertionError('SHA256 mismatch: ' + name)
    table = options['table'].replace('"', '""')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
        return pd.read_sql_query(f'SELECT * FROM "{table}" NOT INDEXED', connection)
'''

R_PRELUDE = '''data <- list()
results <- list()
checks <- list()
args <- commandArgs(FALSE)
script <- sub("^--file=", "", args[grepl("^--file=", args)])
base <- dirname(normalizePath(script))
wb_read <- function(name, digest, fmt, options=list()) {
  path <- file.path(base, name)
  hash <- system2("shasum", c("-a", "256", shQuote(path)), stdout=TRUE)
  if (length(hash) != 1L || substr(hash,1,64) != digest) stop(paste("SHA256 mismatch:", name))
  switch(fmt,
    csv=do.call(read.csv, c(list(file=path, check.names=FALSE, stringsAsFactors=FALSE, blank.lines.skip=FALSE, na.strings=c("", "NA")), options)),
    dta=as.data.frame(haven::read_dta(path)), sav=as.data.frame(haven::read_sav(path)), xlsx=openxlsx::read.xlsx(path, sheet=if(is.null(options$sheet)) 1 else options$sheet, check.names=FALSE, skipEmptyRows=FALSE, skipEmptyCols=FALSE),
    parquet=as.data.frame(arrow::read_parquet(path)), stop("Unsupported source format"))
}
wb_check <- function(actual, expected, absolute, relative, label) {
  if (length(actual)!=1 || !is.finite(actual) || abs(actual-expected)>absolute+relative*abs(expected))
    stop(paste(label, actual, "!=", expected))
}
'''

STATA_PRELUDE = '''version 18
set more off
set type double
capture program drop wb_repost
program define wb_repost, eclass
    args beta covariance
    ereturn repost b=`beta' V=`covariance', rename
end
capture program drop wb_sha
program define wb_sha
    args filename expected
    tempfile digestfile
    shell shasum -a 256 "`filename'" > "`digestfile'"
    tempname fh
    file open `fh' using "`digestfile'", read text
    file read `fh' line
    file close `fh'
    if substr("`line'",1,64) != "`expected'" {
        display as error "SHA256 mismatch"
        exit 9
    }
end
'''

# Keep existing CSV-only script bytes stable. Statistical-file sources select
# the corrected native readers explicitly when the plan consumes that format.
CSV_PYTHON_PRELUDE = PYTHON_PRELUDE[:PYTHON_PRELUDE.index("    if fmt in {'dta', 'sav'}:")] + '''    readers = {'csv': pd.read_csv, 'dta': pd.read_stata, 'sav': pd.read_spss,
               'xlsx': pd.read_excel, 'parquet': pd.read_parquet}
''' + PYTHON_PRELUDE[PYTHON_PRELUDE.index("    return readers[fmt]"):]
CSV_R_PRELUDE = R_PRELUDE.replace('dta=as.data.frame(haven::read_dta(path)), sav=as.data.frame(haven::read_sav(path)),',
    'dta=haven::read_dta(path), sav=haven::read_sav(path),')


def reader_translation(fmt,options,language):
    """Translate declared reader fields; no unchecked reader kwargs escape."""
    options=dict(options or {})
    transpose=options.pop('transpose',False)
    if type(transpose) is not bool or transpose:
        refuse('Transpose requires an equivalent column/type projection','UNSUPPORTED_READ_OPTIONS')
    sheet=options.pop('sheet_name',None)
    text=options.pop('text_columns',{})
    exact=options.pop('integer_columns',{})
    nearest=options.pop('exact_decimals',False)
    blank=options.pop('blank_names',[])
    if exact and (fmt!='csv' or not isinstance(exact,Mapping) or any(
            not isinstance(name,str) or kind not in {'int64','uint64','Int64','UInt64','float64'} for name,kind in exact.items())):
        refuse('Only a CSV source names integer columns','UNSUPPORTED_READ_OPTIONS')
    if type(nearest) is not bool or (nearest and fmt!='csv'):
        refuse('Only a CSV source declares how decimals are read','UNSUPPORTED_READ_OPTIONS')
    if blank and (fmt!='csv' or not set(blank)<set(options.get('names') or ())):
        refuse('Blank columns must be among the named CSV columns','UNSUPPORTED_READ_OPTIONS')
    if text and (fmt not in {'csv','xlsx'} or not isinstance(text,Mapping)
            or any(not isinstance(name,str) or type(at) is not int or at<1 for name,at in text.items())):
        refuse('Only a CSV or Excel source names text columns and their positions','UNSUPPORTED_READ_OPTIONS')
    if fmt=='sqlite':
        if options or not isinstance(sheet,str) or not sheet:
            refuse('A SQLite source names one table','UNSUPPORTED_READ_OPTIONS')
        if language!='python':
            refuse('Only a Python script can read a SQLite database. Export the Python script, or import the data as CSV',
                   'UNSUPPORTED_SOURCE_FORMAT')
        return {'table':sheet},{}
    if fmt!='xlsx' and sheet not in {None,''}:
        refuse('sheet_name is only meaningful for Excel','UNSUPPORTED_READ_OPTIONS')
    if fmt=='xlsx':
        if options or (sheet is not None and (not isinstance(sheet,str) or not sheet)):
            refuse('Unsupported Excel reader options','UNSUPPORTED_READ_OPTIONS')
        kwargs={'sheet_name':sheet or 0} if language=='python' else {'sheet':sheet or 1}
        if text and language=='python':kwargs['dtype']=dict.fromkeys(text,'str')
        return kwargs,{'sheet':sheet}
    if fmt!='csv':
        if options:refuse('Unsupported statistical-file reader options','UNSUPPORTED_READ_OPTIONS')
        return {},{}
    allowed={'delimiter','sep','encoding','header','names'}
    if set(options)-allowed:refuse('Unknown CSV reader options','UNSUPPORTED_READ_OPTIONS')
    if 'delimiter' in options and 'sep' in options and options['delimiter']!=options['sep']:
        refuse('Conflicting CSV delimiters','UNSUPPORTED_READ_OPTIONS')
    delimiter=options.get('delimiter',options.get('sep',','))
    if delimiter not in {',',';','|','\t'}:refuse('Unsupported CSV delimiter','UNSUPPORTED_READ_OPTIONS')
    encodings={'utf-8':('utf-8','UTF-8'),'utf8':('utf-8','UTF-8'),'utf-8-sig':('utf-8-sig','UTF-8'),'latin1':('latin1','ISO-8859-1'),'iso-8859-1':('latin1','ISO-8859-1'),'cp1252':('cp1252','windows-1252')}
    encoding=options.get('encoding','utf-8')
    if not isinstance(encoding,str) or encoding.lower() not in encodings:
        refuse('Unsupported CSV encoding','UNSUPPORTED_READ_OPTIONS')
    py_encoding,native_encoding=encodings[encoding.lower()]
    header=options.get('header',0);names=options.get('names')
    if header is not None and (type(header) is not int or header!=0):
        refuse('Only first-row and explicitly named headerless CSV are supported','UNSUPPORTED_READ_OPTIONS')
    if names is not None:
        if not isinstance(names,(list,tuple)):refuse('CSV names must be a list','UNSUPPORTED_READ_OPTIONS')
        names=[identifier(c) for c in names]
        if not names or len(names)!=len(set(names)):refuse('CSV names must be nonempty and unique','UNSUPPORTED_READ_OPTIONS')
    if header is None and not names:
        refuse('Headerless CSV requires explicit column identities','UNSUPPORTED_READ_OPTIONS')
    native={'delimiter':delimiter,'encoding':native_encoding,'header':header,'names':names,'blank':list(blank)}
    if language=='python':
        kwargs={'sep':delimiter,'encoding':py_encoding,'header':header}
        if names is not None:kwargs['names']=names
        if blank:kwargs.update(index_col=False,usecols=list(range(len(names))))
        if nearest:kwargs.update(float_precision='round_trip',low_memory=False)
    else:
        kwargs={'sep':delimiter,'fileEncoding':native_encoding,'header':header is not None}
        if names is not None:kwargs['col.names']=names
    if text:
        native['text']=dict(text)
        if language=='python':kwargs['dtype']=dict.fromkeys(text,'str')
    if exact and language=='python':kwargs['dtype']={**kwargs.get('dtype',{}),**exact}
    return kwargs,native

def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (tuple, list, Mapping)):
        for item in value.values() if isinstance(value, Mapping) else value:
            yield from _strings(item)


@dataclass
class RenderContext:
    language: str
    datasets: dict = field(default_factory=dict)
    model_steps: dict = field(default_factory=dict)
    model_parameters: dict = field(default_factory=dict)
    model_indices: dict = field(default_factory=dict)
    distributions: dict = field(default_factory=dict)
    postestimation_helpers: bool = False
    helpers: set = field(default_factory=set)
    wide: dict = field(default_factory=dict)
    checked_integers: set = field(default_factory=set)
    checks: list = field(default_factory=list)
    packages: set = field(default_factory=set)
    index: int = 0

    def data(self, key):
        if key not in self.datasets:
            refuse(f'Input {key!r} is not a dataset')
        return self.datasets[key]

    def ref(self, key):
        return {'python': f'data[{key!r}]', 'r': f'data[[{literal(key,"r")}]]', 'stata': self.data(key)}[self.language]

    def assign(self, key, expression):
        return f'{self.ref(key)} {"<-" if self.language == "r" else "="} {expression}'

    def refuse_inexact(self, names):
        language = {'r': 'R', 'stata': 'Stata'}[self.language]
        refuse(f"{language} cannot guarantee exact integers for {', '.join(sorted(names))} beyond the double precision range. "
               "Export Python or convert the identifiers to text before analysis.", 'INEXACT_INTEGER')

    def check_integers(self, step, registered):
        if self.language == 'python':
            return
        inputs = {name for key in step.inputs for name in self.wide.get(key, {})}
        produced = set(step.expected.get('integer_columns', ())) if step.kind == 'data_operation' else set()
        if not (inputs or produced):
            return
        if registered:
            used = registered.referenced_columns(step.parameters)
            if registered.secondary_input and not used:
                used = {c for c in inputs if any(c not in self.wide.get(key, {}) for key in step.inputs)}
        elif step.parameters.get('identity') is True:
            used = set()
        else:
            used = set(_strings(step.parameters))
        if step.kind == "model":
            used = set(used) - self.checked_integers
        if affected := (inputs & used) | (produced - inputs):
            self.refuse_inexact(affected)

    def read(self, key, name, digest, fmt, options=None):
        filename(name)
        l = self.language
        options = dict(options or {})
        wide = options.pop('wide_integers', {})
        kinds = options.get('integer_columns', {})
        if (not isinstance(wide, Mapping) or not isinstance(kinds, Mapping)
                or any(not isinstance(c, str) or type(i) is not int or i < 1 for c, i in wide.items())
                or len(set(wide.values())) != len(wide)
                or (fmt == 'csv' and any(kinds.get(c) not in ('int64', 'uint64', 'Int64', 'UInt64') for c in wide))):
            refuse('Invalid integer column positions', 'UNSUPPORTED_READ_OPTIONS')
        decimals = options.pop('decimal_integers', False)
        if type(decimals) is not bool or (decimals and (not wide or fmt != "csv")):
            refuse('Decimal integer parsing needs identified CSV integers', 'UNSUPPORTED_READ_OPTIONS')
        if wide and l != 'python':
            if fmt != 'csv':
                self.refuse_inexact(wide)
            if not isinstance(options.get('text_columns', {}), Mapping):
                refuse('Invalid text column positions', 'UNSUPPORTED_READ_OPTIONS')
            options['text_columns'] = {**options.get('text_columns', {}), **wide}
        options,native=reader_translation(fmt,options,l)
        if l != 'python' and (unbound := {c for c, kind in kinds.items() if kind != 'float64' and c not in wide}):
            self.refuse_inexact(unbound)
        if wide:
            self.wide[key] = {c: kinds.get(c) for c in wide}
        note = []
        if wide and l != 'python':
            columns = ', '.join(identifier(c) for c in wide)
            note = [('*' if l == 'stata' else '#') + ' Keep exact integer identifiers as text: ' + columns]
        if l in {"r", "stata"}:
            self.packages.add("shasum")
        if fmt in {"dta", "sav", "parquet"}:
            self.helpers.add("typed_source")
        if l=="r" and fmt in {"dta", "sav"}:
            self.packages.add("haven")
        if fmt=="parquet" and l!="stata":
            self.packages.add("arrow" if l=="r" else "pyarrow")
        if l=='python':self.packages.update(('numpy','pandas'))
        if l=='python' and fmt in {'dta','sav'}:self.packages.add('pyreadstat')
        if fmt=='xlsx' and l!='stata':self.packages.add('openpyxl' if l=='python' else 'openxlsx')
        if l != 'stata':
            lines=[]
            if decimals and l == 'python':
                options['dtype'].update(dict.fromkeys(wide, 'string'))
                self.packages.add('pyarrow')
                if 'decimal_integers' not in self.helpers:
                    import inspect
                    from ..data_v2 import decimal_integers

                    self.helpers.add('decimal_integers')
                    lines += inspect.getsource(decimal_integers).splitlines()
            if l=='r' and fmt=='csv':
                from .exact_numeric import r_float_parser,R_CSV_PRECISION
                lines+=r_float_parser(self)
                if 'exact_csv_double' not in self.helpers:
                    self.helpers.add('exact_csv_double')
                    lines+=R_CSV_PRECISION.splitlines()
            if fmt=='sqlite' and 'wb_read_sqlite' not in self.helpers:
                self.helpers.add('wb_read_sqlite')
                lines+=SQLITE_READER.splitlines()
            lines.append(self.assign(key, f'{"wb_read_sqlite" if fmt=="sqlite" else "wb_read"}({literal(name,l)}, {literal(digest,l)}, {literal(fmt,l)}, {literal(options or {},l)})'))
            if decimals and l == 'python':
                for column in sorted(wide):
                    target = f'{self.ref(key)}[{column!r}]'
                    message = f"Cannot recover {column} exactly. Check the original CSV and its integer type."
                    lines += [f"wb_exact = decimal_integers({target})", "if wb_exact is None:",
                              f"    raise ValueError({message!r})", f"{target} = wb_exact.astype({kinds[column]!r})"]
            if l=='r' and fmt=='csv':
                lines.append(self.assign(key,f'wb_csv_precision({self.ref(key)}, {literal(name,l)}, {literal(options or {},l)})'))
            if l=='r' and native.get('text'):
                names=literal(list(native['text']),l)
                lines.append(self.assign(key, f'replace({self.ref(key)}, {names}, do.call(read.csv, c(list(file=file.path(base, {literal(name,l)}), check.names=FALSE, stringsAsFactors=FALSE, blank.lines.skip=FALSE, na.strings=c("", "NA"), colClasses="character"), {literal(options or {},l)}))[{names}])'))
            if native.get('blank'):
                drop=(f'{self.ref(key)}.drop(columns={native["blank"]!r})' if l=='python' else
                      f'{self.ref(key)}[, setdiff(names({self.ref(key)}), {literal(native["blank"],l)}), drop=FALSE]')
                lines.append(self.assign(key,drop))
            return note + lines
        commands = {'csv': f'import delimited using {literal(name,l)}, varnames(1) asdouble clear case(preserve)',
                    'dta': f'use {literal(name,l)}, clear',
                    'sav': f'import spss using {literal(name,l)}, clear',
                    'xlsx': f'import excel using {literal(name,l)}, firstrow clear'}
        if fmt not in commands:
            refuse('Stata cannot read this source format', 'UNSUPPORTED_SOURCE_FORMAT')
        if fmt=='csv':
            delimiter='\\t' if native['delimiter']=='\t' else native['delimiter']
            header='1' if native['header'] is not None else 'nonames'
            commands[fmt]=f'import delimited using {literal(name,l)}, varnames({header}) delimiters({literal(delimiter,l)}) encoding({literal(native["encoding"],l)}) bindquotes(strict) maxquotedrows(unlimited) asdouble clear case(preserve)'
            if native.get('text'):
                commands[fmt]+=f' stringcols({" ".join(map(str,native["text"].values()))})'
        if fmt=='xlsx' and native['sheet']:
            commands[fmt]+=f' sheet({literal(native["sheet"],l)})'
        lines=[f'wb_sha {literal(name,l)} {literal(digest,l)}', f'frame create {self.data(key)}', f'frame change {self.data(key)}', commands[fmt]]
        if fmt=='csv' and native['names']:
            lines+=['unab wb_read_columns: _all','local wb_read_count : word count `wb_read_columns\'',f'assert `wb_read_count\' == {len(native["names"])}','rename (`wb_read_columns\') ('+' '.join(native['names'])+')']
        if fmt=='csv' and native['blank']:lines.append('drop '+' '.join(native['blank']))
        return note + lines

    def read_snapshot(self, step, snap):
        kinds = (step.expected.get('integer_columns', {}) if step.kind == 'data_operation'
                 else self.wide.get(step.inputs[0], {}) if step.inputs else {})
        if not isinstance(kinds, Mapping):
            refuse('Invalid snapshot integer columns')
        options = {'text_columns': snap.text_columns, 'exact_decimals': snap.exact_decimals}
        if kinds:
            options['wide_integers'] = {name: at for at, name in enumerate(snap.columns, 1) if name in kinds}
            options['integer_columns'] = {name: kind for name, kind in kinds.items() if kind and name in snap.columns}
        return self.read(step.step_id, snap.filename, snap.sha256, snap.format, options)

    def data_checks(self, step, expected=None):
        expected = expected if expected is not None else step.expected
        l = self.language
        lines = []
        if 'nrows' in expected:
            expr = {'python': f'len({self.ref(step.step_id)})', 'r': f'nrow({self.ref(step.step_id)})', 'stata': '_N'}[l]
            lines += self.numeric_check(step, 'nrows', expr, expected['nrows'])
        if 'columns' in expected:
            columns = [str(c) for c in expected['columns']]
            if l == 'stata':
                for c in columns: identifier(c)
                name = f'wb_check_{len(self.checks)}'
                lines += ['unab wb_columns: _all', f'scalar {name} = (`"`wb_columns\'"\' == {literal(" ".join(columns),l)})']
                self.checks.append(f'assert {name} == 1')
            else:
                actual = f'list({self.ref(step.step_id)}.columns)' if l == 'python' else f'names({self.ref(step.step_id)})'
                code = f'assert {actual} == {literal(columns,l)}' if l == 'python' else f'stopifnot(identical({actual}, {literal(columns,l)}))'
                # Capture the column assertion now, while numerical checks remain deferred.
                lines.append(code)
        if 'integer_columns' in expected:
            types = expected['integer_columns']
            if not isinstance(types, Mapping) or any(c not in expected.get('columns', ()) or
                    kind not in ('int64', 'uint64', 'Int64', 'UInt64') for c, kind in types.items()):
                refuse('Invalid expected integer columns')
            self.wide[step.step_id] = types
            for name in types:
                target = self.ref(step.step_id)
                if l == 'python':
                    lines.append(f'assert pd.api.types.is_integer_dtype({target}[{name!r}]), {("Expected exact integers in " + name)!r}')
                elif l == 'r':
                    lines.append(f'stopifnot(is.character({target}[[{literal(name,l)}]]))')
                else:
                    lines.append('confirm string variable ' + identifier(name))
        elif l != 'python' and step.step_id not in self.wide:
            carried = {c: kind for key in step.inputs for c, kind in self.wide.get(key, {}).items()
                       if c in expected.get('columns', ())}
            if carried:
                self.wide[step.step_id] = carried
        unknown = set(expected) - {'nrows', 'columns', 'integer_columns'}
        if "operation_version" in expected:
            from workbench.data_operation_registry import get_data_operation
            declaration = get_data_operation(step.operation)
            if not declaration or not declaration.previous_versions or expected["operation_version"] != declaration.operation_version:
                refuse("Operation version or column types differ from the declared transformation")
            unknown.discard("operation_version")
            if declaration.records_column_types:
                inputs, outputs = expected.get("input_types"), expected.get("output_types")
                if (not isinstance(inputs, Mapping) or set(inputs) != declaration.referenced_columns(step.parameters)
                        or not isinstance(outputs, Mapping) or set(outputs) != declaration.output_columns(step.parameters, set())
                        or not set(outputs).issubset(expected.get("columns", ()))):
                    refuse("Operation version or column types differ from the declared transformation")
                unknown -= {"input_types", "output_types"}
        if "selection" in expected:
            from workbench.data_operation_registry import get_data_operation
            declaration = get_data_operation(step.operation)
            if not declaration or not declaration.selects_input_rows or not expected["selection"]:
                refuse("Missing selection evidence or operation does not select rows")
            unknown.remove("selection")
        if unknown: refuse(f'Unsupported data expected fields: {sorted(unknown)}')
        return lines

    def numeric_check(self, step, kind, expression, expected):
        tol = step.tolerances.get(kind, DEFAULT_TOLERANCES.get(kind, {'abs':0.0,'rel':0.0}))
        if kind == "statistics.p_value" and step.parameters.get("fit_policy_version", 1) >= 7:
            if not 0 <= expected <= 1:
                refuse("A probability must be between zero and one. Refit before exporting.")
            if expected == 0:
                tol = {"abs": 0., "rel": 0.}
            elif expected >= sys.float_info.min:
                scale = DEFAULT_TOLERANCES["statistics.value"]
                log_limit = scale["abs"] + scale["rel"] * abs(math.log(expected))
                cap = -expected * math.expm1(-log_limit)
                if cap < tol["abs"] + tol["rel"] * expected:
                    tol = {"abs": cap, "rel": 0.}
        expected = literal(expected, self.language)
        absolute, relative = literal(tol['abs'],self.language), literal(tol['rel'],self.language)
        label = literal(step.step_id + ':' + kind,self.language)
        if self.language == 'stata':
            name = f'wb_number_{len(self.checks)}'
            self.checks.append(f'assert !missing({name}) & abs({name}-({expected})) <= {absolute}+{relative}*abs({expected})')
            return [f'scalar {name} = {expression}']
        index = len(self.checks)
        if self.language == 'python':
            self.checks.append(f'wb_check(checks[{index}], {expected}, {absolute}, {relative}, {label})')
            return [f'checks.append(float({expression}))']
        self.checks.append(f'wb_check(checks[[{index+1}]], {expected}, {absolute}, {relative}, {label})')
        return [f'checks[[{index+1}]] <- as.numeric({expression})']
