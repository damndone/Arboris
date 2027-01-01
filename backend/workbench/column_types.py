"""The column type rule a run was made under.

Version 2 converts a column only when no value is lost (``cleaning.read_column``) and reads a CSV file
as ``tabular_io.csv_options`` describes. Version 1, the rule before v1.9.2, converted a column when 80
to 90 per cent of it was numeric and lost the rest, and read decimals to about 15 digits.
Version 3 also checks integer promotion before converting back from a decimal and matches integer
missing codes without rounding. Version 4 also preserves integral decimal and exponent tokens.
A saved analysis reruns under its recorded rule unless upgraded.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

LOSSY, PRECISE_CSV, EXACT_INTEGERS = 1, 2, 3
DECIMAL_INTEGERS = 4
CURRENT = DECIMAL_INTEGERS
RECORD_KEY = "column_types_version"
_VERSIONS = (LOSSY, PRECISE_CSV, EXACT_INTEGERS, DECIMAL_INTEGERS)
CHOICES = tuple(map(str, _VERSIONS))

_version: ContextVar[int] = ContextVar("column_types_version", default=CURRENT)
_promotion: ContextVar[bool | None] = ContextVar("checked_integer_promotion", default=None)


def version_in_force() -> int:
    return _version.get()


def checks_integer_promotion() -> bool:
    override = _promotion.get()
    return version_in_force() >= EXACT_INTEGERS if override is None else override


@contextmanager
def integer_promotion(checked: bool) -> Iterator[None]:
    """A saved transformation owns its conversion rule independently of its source file."""
    token = _promotion.set(checked)
    try:
        yield
    finally:
        _promotion.reset(token)


def recorded_version(inputs: Mapping[str, Any] | None) -> int:
    """The rule in a run's sealed form. A run saved before the rule was recorded used the first one."""
    if inputs is None:
        return CURRENT
    version = (inputs.get("form") or {}).get(RECORD_KEY, LOSSY)
    if type(version) is not int or version not in _VERSIONS:
        raise ValueError(f"The saved run records an unknown column type rule: {version!r}.")
    return version


def run_version(run_root: Path) -> int:
    from .lineage.run_inputs import RUN_INPUTS_FILENAME, read_run_inputs

    return recorded_version(read_run_inputs(run_root) if (run_root / RUN_INPUTS_FILENAME).is_file() else None)


def version_facts(run_root: Path) -> list[str]:
    """The rule in words, for a run that recorded one. A run saved before versions existed says nothing."""
    from .lineage.run_inputs import RUN_INPUTS_FILENAME, read_run_inputs

    if not (run_root / RUN_INPUTS_FILENAME).is_file():
        return []
    inputs = read_run_inputs(run_root)
    return [f"Column type rule: version {recorded_version(inputs)}"] if RECORD_KEY in (inputs.get("form") or {}) else []


def raw_file_version(path: Path) -> int:
    """The rule for reading a file as uploaded: its run's, or the current one for a file no run owns."""
    return run_version(path.parent.parent) if path.parent.name == "raw_snapshot" else CURRENT


def saved_table_version(path: Path) -> int:
    """The rule for a table a run wrote: that run's, so an operation repeated on it gives the same values."""
    from .lineage.run_inputs import RUN_INPUTS_FILENAME

    return next((run_version(folder) for folder in path.parents if (folder / RUN_INPUTS_FILENAME).is_file()), CURRENT)


def record_version(form: dict[str, Any], *, new_analysis: bool) -> None:
    """Seal the rule into the form: the current one for a new analysis, the source's or the chosen one for a rerun."""
    if new_analysis:
        form[RECORD_KEY] = CURRENT
    elif RECORD_KEY in form:
        chosen = str(form[RECORD_KEY])
        if chosen not in CHOICES:
            raise ValueError(f"Choose column type rule {' or '.join(CHOICES)}, or leave the saved one.")
        form[RECORD_KEY] = int(chosen)


@contextmanager
def applying(version: int) -> Iterator[None]:
    token = _version.set(version)
    try:
        yield
    finally:
        _version.reset(token)
