"""Native output encoders (native/io_writers) that write the bytes their Python references write.

Build with ``native/io_writers/build.py``. An absent build selects the references. A
build for another ABI fails. A build that disagrees with its references on the load-time
fixtures stands aside with a warning, because then this Python's float repr, json or csv
module is not the one the encoders were checked against. Every encoder returns None for a
shape it does not handle, and the caller then runs the reference.
"""
from __future__ import annotations

import csv
import importlib.util
import io
import json
import logging
import math
import os
import struct
import sys
import sysconfig
from functools import lru_cache
from pathlib import Path
from typing import Any


_LOG = logging.getLogger(__name__)
_ABI_VERSION = 1
_NAME = "_arboris_io" + sysconfig.get_config_var("EXT_SUFFIX")
DTA_MISSING_DOUBLE = struct.pack("<Q", 0x7FE0000000000000)
DTA_MISSING_LONG = struct.pack("<I", 0x7FFFFFE5)


def _directory() -> Path:
    return Path(__file__).resolve().parents[2] / "local/native-io"


def clone_private_file(source: Path, target: Path) -> bool:
    """Try copy-on-write into a fresh private directory without changing the source."""
    if sys.platform != "darwin" or (native := module()) is None:
        return False
    with source.open("rb") as handle:
        return native.clone_file(handle.fileno(), os.fsencode(target))


def _open(path: Path):
    spec = importlib.util.spec_from_file_location("_arboris_io", path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load the native io extension")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    version = getattr(module, "ABI_VERSION", None)
    if type(version) is not int or version != _ABI_VERSION:
        raise RuntimeError("native io ABI mismatch; rebuild with native/io_writers/build.py")
    return module


@lru_cache(maxsize=1)
def module():
    """The loaded extension, or None for the Python references."""
    directory = _directory()
    path = directory / _NAME
    if not path.is_file():
        if any(directory.glob("_arboris_io*")):
            raise RuntimeError("native io interpreter ABI mismatch; rebuild with this interpreter")
        return None
    from .native_build import NativeBuildError, verify_build

    try:
        verify_build(Path(__file__).resolve().parents[2] / "native/io_writers", directory)
    except NativeBuildError as error:
        raise RuntimeError(f"{error}") from error
    loaded = _open(path)
    failed = _first_disagreement(loaded)
    if failed:
        _LOG.warning("native io %s differs from its Python reference; using the Python path", failed)
        return None
    return loaded


# --------------------------------------------------------------- references for the self-check

def _json_cases() -> list[Any]:
    floats = [0.1, -0.0, 1e16, 1e-7, 123456789.125, 5e-324, 1.7976931348623157e308, float("nan"),
              float("inf"), -float("inf"), 2.0**53 + 2, 1 / 3]
    return [
        {"a": floats, "b": [1, -2, 10**30, True, False, None], "c": {}, "d": [], "e": ()},
        {"text": ["plain", 'q"uote', "back\\slash", "\b\f\n\r\t\x00\x1f\x7f", "é中文", "😀", " "]},
        [{"nested": [[[]], [{}], [{"z": 1, "a": 2}]]}],
        {"z": 1, "y": {"b": 2, "a": [3, {"d": 4, "c": 5}]}, "é": 0, "E": 1},
    ]


def _json_options() -> list[dict[str, Any]]:
    return [
        {"indent": 2, "ensure_ascii": False},
        {"indent": 2, "ensure_ascii": True},
        {"indent": None, "sort_keys": True},
        {"indent": 0, "sort_keys": True, "ensure_ascii": False},
        {"indent": None, "separators": (",", ":"), "ensure_ascii": False},
    ]


def _reference_json_safe(value: Any) -> Any:
    import numpy as np  # loaded with the first conversion, so importing this module stays cheap for the CLI

    kind = type(value)
    if kind is float:
        return value if math.isfinite(value) else None
    if kind is dict:
        return {str(key): _reference_json_safe(item) for key, item in value.items()}
    if kind is list:
        return [_reference_json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return _reference_json_safe(value.item())
    return value


def _reference_dta_rows(columns: list[tuple], rows: int) -> bytes:
    out = bytearray()
    for row in range(rows):
        for column in columns:
            kind, values = column[0], column[1]
            if kind == "d":
                number = float(values[row])
                out += DTA_MISSING_DOUBLE if math.isnan(number) else struct.pack("<d", number)
            elif kind == "l":
                missing = column[2] is not None and bool(column[2][row])
                out += DTA_MISSING_LONG if missing else struct.pack("<i", int(values[row]))
            else:
                width = column[2]
                text = b"" if values[row] is None else values[row].encode("utf-8").split(b"\0", 1)[0]
                out += text + b"\0" * (width - len(text))
    return bytes(out)


def _csv_reference(rows: list[list[Any]]) -> bytes:
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows(rows)
    return stream.getvalue().encode("utf-8")


def _first_disagreement(loaded) -> str | None:
    import numpy as np

    for value in _json_cases():
        for options in _json_options():
            separators = options.get("separators") or ((",", ": ") if options.get("indent") is not None else (", ", ": "))
            indent = options.get("indent")
            native = loaded.encode_json(value, None if indent is None else " " * indent, options.get("sort_keys", False),
                                        options.get("ensure_ascii", True), True, *separators)
            if native != json.dumps(value, **options).encode("utf-8"):
                return "encode_json"
    if loaded.encode_json({"a": "\ud800"}, None, False, False, True, ", ", ": ") is not None:
        return "encode_json"
    sample = {"a": [1.5, float("nan"), {"b": np.float64(2.5), 3: [np.int64(4), float("inf")]}], "c": None, 4: True}
    if loaded.json_safe(sample, _reference_json_safe) != _reference_json_safe(sample):
        return "json_safe"
    from .canonical import _canonical_float, _encode_numbers

    rng = np.random.default_rng(20261103)
    floats = [*rng.normal(size=500).tolist(), *(10.0 ** np.arange(-30, 30)).tolist(), 1e-6, 9.99e-7, 1e21,
              9.999e20, -0.0, 0.0, 5e-324, 1.7976931348623157e308, 0.1, 100.0, 123456789012345680.0]
    integers = [0, -1, 2**63 - 1, -(2**63), *rng.integers(-10**12, 10**12, size=200).tolist()]
    if (loaded.canonical_list(floats) != "[" + ",".join(_canonical_float(item) for item in floats) + "]"
            or loaded.canonical_list(integers) != "[" + ",".join(_encode_numbers(integers)) + "]"
            or loaded.canonical_list(["a", "1 2", "~"]) != '["a","1 2","~"]'
            or loaded.canonical_list([1, 1.0]) is not None
            or loaded.canonical_list_kind(["a", 'b"']) != 0 or loaded.canonical_list_kind([1.0, float("nan")]) != 0
            or loaded.canonical_list_kind([1, 10**30]) != 0 or loaded.canonical_list_kind([True]) != 0):
        return "canonical_list"
    values = np.array([0.1, -0.0, float("nan"), 1e16, float("inf"), 2.5e-7, 3.0])
    texts = ["x", "a,b", 'q"q', "line\nbreak", "cr\r", None, "é"]
    integers = np.array([0, -5, 2**62, 7, -(2**63), 1, 2], dtype=np.int64)
    if (loaded.canonical_array_block(np.array(floats), False, False) != loaded.canonical_list(floats)[1:-1].encode()
            or loaded.canonical_array_block(values, False, True) != b"0.1,0,null,10000000000000000,null,2.5e-7,3"
            or loaded.canonical_array_block(integers, True, False) != loaded.integer_labels(integers)):
        return "canonical_array_block"
    if (loaded.canonical_frame_block([("f", values[:2]), ("s", texts[:2]), ("i", integers[:2])], 2)
            != b'[0.1,"x",0],[0,"a,b",-5]' or loaded.canonical_frame_block([("f", values)], 7) is not None):
        return "canonical_frame_block"
    if loaded.column_records(("x", "k", "t"), [("f", values), ("i", integers), ("o", texts)], 7, True) != [
        {"x": float(x) if math.isfinite(x) else None, "k": int(k), "t": t}
        for x, k, t in zip(values, integers, texts, strict=True)
    ]:
        return "column_records"
    if loaded.integer_labels(integers) != json.dumps(list(map(str, integers)), separators=(",", ":"))[1:-1].encode():
        return "integer_labels"
    flags = np.array([True, False, True, True, False, False, True])
    expected = _csv_reference([
        ["" if math.isnan(number) else repr(number), text, int(whole), bool(flag), 1.5, None]
        for number, text, whole, flag in zip(values.tolist(), texts, integers.tolist(), flags.tolist())
    ] + [[""], [None]])
    columns = [("f", values), ("o", texts), ("i", integers), ("b", flags.view(np.uint8)), ("o", [1.5] * 7),
               ("o", [None] * 7)]
    native = loaded.csv_rows(columns, 0, 7, 7, "\n") + loaded.csv_rows([("o", ["", None])], 0, 2, 2, "\n")
    if native != expected:
        return "csv_rows"
    texts = ["ab", None, "", "a\0b", "é", "xyz"]
    columns = [("d", np.array([1.5, float("nan"), -0.0, -float("inf"), 8.988465674311579e307, 2.0])),
               ("l", np.array([1, 2, -2147483648, 2147483620, 0, 5], dtype=np.int32),
                np.array([0, 1, 0, 0, 0, 1], dtype=np.uint8)),
               ("s", texts, 3)]
    if (loaded.dta_rows(columns, 0, 6, 6) != _reference_dta_rows(columns, 6)
            or loaded.utf8_extent(texts) != (3, 3) or loaded.utf8_extent([None]) != (-1, -1)
            or loaded.utf8_extent(["a", 1]) is not None):
        return "dta_rows"
    return None


# --------------------------------------------------------------- encoders

def canonical_array_sha256(value, *, text_fields=(), nonfinite_as_null=False) -> str:
    """Stream legacy canonical-v1 array bytes, optionally inside a flat metadata mapping."""
    import hashlib
    import unicodedata
    import numpy as np
    import pandas as pd

    from .canonical import CanonicalJSONError, canonical_json_v1

    digest = hashlib.sha256()
    if nonfinite_as_null and not (isinstance(value, np.ndarray) and value.ndim == 1 and value.dtype.kind == "f"):
        raise TypeError("null substitution requires a floating-point vector")

    def update(item, as_text=False):
        if not isinstance(item, (np.ndarray, pd.Series)):
            digest.update(canonical_json_v1(item).encode())
            return
        if item.ndim not in (1, 2) or (as_text and item.ndim != 1):
            raise ValueError("expected a vector or numeric matrix")
        width = item.shape[1] if item.ndim == 2 else 1
        stride = max(1, 4096 // max(1, width))
        numeric = item.dtype in (np.dtype(float), np.dtype(np.int64), np.dtype(bool))
        loaded = module() if numeric else None
        digest.update(b"[")
        for offset in range(0, len(item), stride):
            if offset:
                digest.update(b",")
            rows = slice(offset, offset + stride)
            block = item.iloc[rows] if isinstance(item, pd.Series) else item[rows]
            if loaded is not None:
                data = np.require(block, requirements=["C", "A"])
                encoded = loaded.canonical_array_block(data, as_text, nonfinite_as_null)
                if encoded is None:
                    raise CanonicalJSONError("canonical JSON does not allow NaN or Infinity")
            else:
                elements = list(map(str, block)) if as_text else block.tolist()
                if nonfinite_as_null:
                    elements = [x if math.isfinite(x) else None for x in elements]
                encoded = canonical_json_v1(elements)[1:-1].encode()
            digest.update(encoded)
        digest.update(b"]")

    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise CanonicalJSONError("canonical JSON object keys must be strings")
        fields = {unicodedata.normalize("NFC", key): item for key, item in value.items()}
        if len(fields) != len(value):
            raise CanonicalJSONError("Unicode normalization produced duplicate object keys")
        digest.update(b"{")
        for index, key in enumerate(sorted(fields)):
            if index:
                digest.update(b",")
            digest.update(canonical_json_v1(key).encode() + b":")
            update(fields[key], key in text_fields)
        digest.update(b"}")
    else:
        update(value)
    return digest.hexdigest()


def canonical_frame_sha256(frame, scalar):
    """Hash columns, index and rows with canonical-v1 scalar tags for non-primitive values."""
    import hashlib
    import numpy as np
    import pandas as pd

    from .canonical import canonical_json_v1

    primitive = {"b": bool, "i": np.int64, "f": float}

    def native_rows(block):
        specs = []
        for _, column in block.items():
            dtype = column.dtype
            if isinstance(dtype, np.dtype) and dtype.kind in primitive and dtype.itemsize <= 8:
                data = np.require(column, dtype=primitive[dtype.kind], requirements=["C", "A"])
                specs.append((dtype.kind, data))
            elif isinstance(dtype, (np.dtype, pd.DatetimeTZDtype)) and dtype.kind == "M":
                specs.append(("o", ['{"type":"datetime","value":"' + value.isoformat() + '"}' for value in column]))
            else:
                values = list(column)
                if loaded.canonical_list_kind(values) == 1:
                    specs.append(("s", values))
                else:
                    tagged = [scalar(value) for value in values]
                    if any(type(value) in (int, float) for value in tagged):
                        return None
                    specs.append(("o", [canonical_json_v1(value) for value in tagged]))
        return loaded.canonical_frame_block(specs, len(block))

    loaded = module()
    digest = hashlib.sha256(b'{"columns":')
    digest.update(canonical_json_v1([scalar(value) for value in frame.columns]).encode())
    digest.update(b',"index":[')
    index = frame.index
    numeric = type(index) is pd.Index and index.dtype == np.dtype(np.int64)
    if type(index) is pd.RangeIndex:
        numeric = all(-(2**63) <= value < 2**63 for value in (index.start, index.stop, index.step))
    stride = 4096 if numeric or index.dtype.kind != "O" else max(1, len(index))
    for start in range(0, len(index), stride):
        if start:
            digest.update(b",")
        labels = index[start:start + stride]
        if numeric and loaded is not None:
            digest.update(loaded.canonical_array_block(np.require(labels, requirements=["C", "A"]), False, False))
        else:
            digest.update(canonical_json_v1([scalar(value) for value in labels])[1:-1].encode())
    digest.update(b'],"rows":[')
    stride = max(1, 4096 // max(1, len(frame.columns)))
    for start in range(0, 0 if frame.empty else len(frame), stride):
        if start:
            digest.update(b",")
        block = frame.iloc[start:start + stride]
        encoded = native_rows(block) if loaded is not None else None
        if encoded is None:
            rows = [[scalar(value) for value in row] for row in block.itertuples(index=False, name=None)]
            encoded = canonical_json_v1(rows)[1:-1].encode()
        digest.update(encoded)
    digest.update(b"]}")
    return digest.hexdigest()


def column_records(fields, *, null_nonfinite=False):
    """Materialize declared output rows from aligned vectors and repeated string labels."""
    import numpy as np

    lengths = {len(column) for column in fields.values() if type(column) is not str}
    if (len(lengths) != 1 or any(type(key) is not str for key in fields)
            or any(isinstance(column, np.ndarray) and column.ndim != 1 for column in fields.values())):
        raise ValueError("expected equally sized vectors with string names")
    rows = lengths.pop()
    names = tuple(fields)
    loaded = module()
    result = []
    for start in range(0, rows, 4096):
        stop = min(start + 4096, rows)
        specs = []
        for column in fields.values():
            if type(column) is str:
                specs.append(("o", [column] * (stop - start)))
            elif isinstance(column, np.ndarray) and column.dtype.kind in "fi" and column.dtype.itemsize <= 8:
                dtype = float if column.dtype.kind == "f" else np.int64
                specs.append((column.dtype.kind, np.require(column[start:stop], dtype=dtype, requirements=["C", "A"])))
            elif isinstance(column, np.ndarray):
                specs.append(("o", column[start:stop].tolist()))
            else:
                specs.append(("o", list(column[start:stop])))
        if loaded is not None:
            result.extend(loaded.column_records(names, specs, stop - start, null_nonfinite))
        else:
            vectors = [data if kind == "o" else memoryview(data) for kind, data in specs]
            for row in zip(*vectors, strict=True):
                result.append({key: None if null_nonfinite and kind == "f" and not math.isfinite(value) else value
                               for key, (kind, _), value in zip(names, specs, row, strict=True)})
    return result


def row_label_bytes(labels) -> bytes:
    """Encode one index batch as compact UTF-8 JSON string elements without brackets."""
    import numpy as np
    import pandas as pd

    numeric = type(labels) is pd.Index and labels.dtype == np.dtype("int64")
    unit_range = type(labels) is pd.RangeIndex and labels.step == 1 and -(2**63) <= labels.start <= labels.stop <= 2**63
    if (numeric or unit_range) and (loaded := module()) is not None:
        values = labels.to_numpy(copy=False)
        if values.flags.c_contiguous and values.flags.aligned:
            return loaded.integer_labels(values)
    encoded = json.dumps([str(label) for label in labels], ensure_ascii=False, separators=(",", ":"))
    return encoded[1:-1].encode("utf-8")


def json_bytes(value: Any, *, indent: int | None = None, sort_keys: bool = False, ensure_ascii: bool = True,
               allow_nan: bool = True, separators: tuple[str, str] | None = None) -> bytes | None:
    """UTF-8 bytes of ``json.dumps(value, ...)``, or None for the json module to write."""
    loaded = module()
    if loaded is None or (indent is not None and type(indent) is not int):
        return None
    if separators is None:
        separators = (",", ": ") if indent is not None else (", ", ": ")
    return loaded.encode_json(value, None if indent is None else " " * indent, sort_keys, ensure_ascii,
                              allow_nan, *separators)


def json_safe(value: Any, reference) -> Any:
    """``reference(value)`` for a recursive JSON-safe conversion; exact builtins natively."""
    loaded = module()
    return reference(value) if loaded is None else loaded.json_safe(value, reference)


def canonical_list_kind(values: list | tuple) -> int:
    """1 plain strings, 2 finite exact numbers, 0 for the canonical reference checks."""
    loaded = module()
    return 0 if loaded is None else loaded.canonical_list_kind(values)


def canonical_list(values: list | tuple) -> str | None:
    """Canonical-v1 text of a homogeneous number or plain-string list, or None."""
    loaded = module()
    return None if loaded is None else loaded.canonical_list(values)


_JSON_OPTIONS = frozenset({"indent", "sort_keys", "ensure_ascii", "allow_nan", "separators"})


def dumps(value: Any, **options: Any) -> str:
    """``json.dumps(value, **options)``, encoded natively where it can be."""
    if options.keys() <= _JSON_OPTIONS:
        data = json_bytes(value, **options)
        if data is not None:
            return data.decode("utf-8")
    return json.dumps(value, **options)
