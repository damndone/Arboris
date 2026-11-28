"""Keep SPSS physical seconds for missing-code comparisons before formatting dates."""
from datetime import datetime, timedelta
import math
import re

from .. import tabular_io
from ..user_missing import normalize_user_missing


# Formats transformed by the locked pyreadstat 1.3.6 read_sav decoder.
_DATE = {"DATE", "ADATE", "EDATE", "JDATE", "SDATE"}
_DATETIME = {"DATETIME", "YMDHMS"}
_TIME = {"TIME", "DTIME"}
_TEMPORAL = _DATE | _DATETIME | _TIME
_ORIGIN = datetime(1582, 10, 14)


def _display(seconds, fmt):
    # Match the decoder's day floor, positive remainder and microsecond rounding.
    def convert(value):
        days = math.floor(value / 86400)
        if fmt in _DATE:
            return (_ORIGIN + timedelta(days=days)).date()
        timestamp = _ORIGIN + timedelta(
            days=days, seconds=int(value % 86400), microseconds=round(value % 1 * 1_000_000)
        )
        return timestamp.time() if fmt in _TIME else timestamp

    if seconds.isna().all():
        return seconds.astype(object)
    try:
        return seconds.map(convert, na_action="ignore")
    except (ValueError, OverflowError) as exc:
        raise tabular_io.StatisticalFileError(f"SPSS {fmt} display is out of range for {seconds.name}") from exc


def read_projection(source, names, labels):
    declared = None if labels is None else normalize_user_missing(labels.get("user_missing_values", {}))
    formats = {}
    affected = set()
    if declared is None or any(name in declared for name in names):
        # A header-only read chooses the decoder without reading observation rows.
        _, header = tabular_io._read_native(source, "sav", metadataonly=True,
                                            disable_datetime_conversion=True, usecols=names)
        source.seek(0)
        missing = header.missing_ranges if declared is None else declared
        for name, display in header.original_variable_types.items():
            fmt = re.sub(r"\d+(?:\.\d+)?$", "", display)
            if fmt in _TEMPORAL:
                formats[name] = fmt
                if name in missing:
                    affected.add(name)
    if not affected:
        frame, labels = tabular_io.read_statistical_columns_with_labels(source, "sav", names, labels=labels)
        return frame, labels, {}

    if tabular_io._pyreadstat().__version__ != "1.3.6":
        raise tabular_io.StatisticalFileError("SPSS temporal missing values require the verified pyreadstat 1.3.6 decoder")
    frame, meta = tabular_io._read_native(source, "sav", apply_value_formats=False,
                                          disable_datetime_conversion=True, usecols=names)
    labels = tabular_io._statistical_labels(meta, "sav") if labels is None else labels
    physical = {name: frame[name] for name in affected}
    for name, fmt in formats.items():
        frame[name] = _display(frame[name], fmt)
    return frame, labels, physical
