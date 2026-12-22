"""Dependency-free canonical JSON and numeric comparison primitives."""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from .native_canonical import encode_numbers as _native_encode_numbers
from .native_canonical import MEASURED_MIN_ITEMS, small_sequence_reference
from .native_io import canonical_list as _native_canonical_list
from .native_io import canonical_list_kind as _native_list_kind


class CanonicalJSONError(ValueError):
    """Raised when a value cannot be represented by canonical JSON v1."""


def finite_number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Expected finite JSON numbers")
    return value


def _unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate field in JSON object")
    return fields


def load_request_json(text: str | bytes) -> Any:
    """Decode one research request without ambiguous keys or non-finite numbers."""
    return json.loads(text, object_pairs_hook=_unique_object, parse_float=finite_number, parse_constant=finite_number)


def _normalize(value: Any) -> Any:
    if isinstance(value, str):
        normalized = unicodedata.normalize("NFC", value)
        if any(0xD800 <= ord(char) <= 0xDFFF for char in normalized):
            raise CanonicalJSONError("canonical JSON does not allow surrogate code points")
        return normalized
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalJSONError("canonical JSON does not allow NaN or Infinity")
        return 0 if value == 0.0 else value
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalJSONError("canonical JSON object keys must be strings")
            normalized_key = _normalize(key)
            if normalized_key in normalized:
                raise CanonicalJSONError(
                    "Unicode normalization produced duplicate object keys"
                )
            normalized[normalized_key] = _normalize(item)
        return normalized
    if isinstance(value, (list, tuple)):
        if len(value) >= MEASURED_MIN_ITEMS and _native_list_kind(value):
            return list(value)  # plain strings, or exact ints and floats that are all finite
        if _plain_string_list(value):
            return list(value)  # ASCII text is already NFC and has no surrogates
        if _numeric_list(value):
            # Same text as normalizing each item: zero is encoded "0" either way.
            if not all(map(math.isfinite, value)):
                raise CanonicalJSONError("canonical JSON does not allow NaN or Infinity")
            return list(value)
        return [_normalize(item) for item in value]
    if value is None or isinstance(value, (bool, int)):
        return value
    raise CanonicalJSONError(
        f"unsupported canonical JSON value: {type(value).__name__}"
    )


def canonical_json_v1(value: Any) -> str:
    """Return deterministic UTF-8-compatible canonical JSON text."""

    normalized = _normalize(value)
    return _encode_json(normalized)


def _encode_json(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return _canonical_int(value)
    if isinstance(value, float):
        return _canonical_float(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        if len(value) >= MEASURED_MIN_ITEMS:
            text = _native_canonical_list(value)
            if text is not None:
                return text
        if value and _plain_string_list(value):
            return '["' + '","'.join(value) + '"]'
        if _numeric_list(value):
            if len(value) >= MEASURED_MIN_ITEMS:
                native = _native_encode_numbers(value)
                if native is not None:
                    return native
            else:
                small_sequence_reference()
            return "[" + ",".join(_encode_numbers(value)) + "]"
        return "[" + ",".join(_encode_json(item) for item in value) + "]"
    if isinstance(value, dict):
        items = (
            json.dumps(key, ensure_ascii=False, separators=(",", ":"))
            + ":"
            + _encode_json(item)
            for key, item in sorted(value.items())
        )
        return "{" + ",".join(items) + "}"
    raise CanonicalJSONError(
        f"unsupported canonical JSON value: {type(value).__name__}"
    )


_NUMBER_TYPES = frozenset({int, float})


def _plain_string_list(value: list | tuple) -> bool:
    """Strings JSON writes as themselves in quotes: printable ASCII, no quote or backslash.

    A 1,000,000-row OLS fingerprint names every analysis row by a decimal id;
    each went through NFC normalization and json.dumps one by one.
    """
    if not value or set(map(type, value)) != {str}:
        return False
    joined = "".join(value)
    return joined.isascii() and joined.isprintable() and '"' not in joined and "\\" not in joined


def _numeric_list(value: list | tuple) -> bool:
    """Only ints and floats (bool is an int subclass and is excluded)."""
    return set(map(type, value)) <= _NUMBER_TYPES


def _encode_numbers(values: list | tuple) -> list[str]:
    """Each distinct number is formatted once.

    Data columns repeat values heavily, and a 1,000,000-row OLS fingerprint
    formatted six million numbers one by one (about 6 s of the 20.9 s import
    + OLS run). Dict keys treat -0.0 and 0.0 as equal, and both encode as "0".
    """
    cache: dict[float | int, str] = {}
    out = []
    append = out.append
    for item in values:
        text = cache.get(item)
        if text is None:
            text = _canonical_int(item) if type(item) is int else _canonical_float(item)
            cache[item] = text
        append(text)
    return out


def _canonical_float(value: float) -> str:
    if not math.isfinite(value):
        raise CanonicalJSONError("canonical JSON does not allow NaN or Infinity")
    if value == 0.0:
        return "0"
    magnitude = abs(value)
    sign, digits, decimal_position = _float_components(value)
    if 1e-6 <= magnitude < 1e21:
        if decimal_position <= 0:
            rendered = "0." + "0" * (-decimal_position) + digits
        elif decimal_position >= len(digits):
            rendered = digits + "0" * (decimal_position - len(digits))
        else:
            rendered = digits[:decimal_position] + "." + digits[decimal_position:]
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        return ("-" if sign else "") + (rendered or "0")
    mantissa = digits[0]
    trailing_digits = digits[1:].rstrip("0")
    if trailing_digits:
        mantissa += "." + trailing_digits
    return ("-" if sign else "") + mantissa + f"e{decimal_position - 1:+d}"


def _float_components(value: float) -> tuple[bool, str, int]:
    text = repr(value).lower()
    sign = text.startswith("-")
    if sign:
        text = text[1:]
    if "e" in text:
        mantissa, exponent_text = text.split("e", 1)
        exponent = int(exponent_text)
    else:
        mantissa = text
        exponent = 0
    integer_part, _, fractional_part = mantissa.partition(".")
    return sign, integer_part + fractional_part, len(integer_part) + exponent


def _canonical_int(value: int) -> str:
    return str(value)


def sha256_canonical(value: Any) -> str:
    """Hash canonical JSON using SHA-256 and return lowercase hexadecimal."""

    return hashlib.sha256(canonical_json_v1(value).encode("utf-8")).hexdigest()


def numbers_equal(
    left: float | int,
    right: float | int,
    *,
    atol: float = 0.0,
    rtol: float = 0.0,
) -> bool:
    """Compare numbers using ``atol + rtol * max(abs(a), abs(b))``."""

    _require_numeric_operand(left, "left")
    _require_numeric_operand(right, "right")
    for name, tolerance in (("atol", atol), ("rtol", rtol)):
        if type(tolerance) not in (int, float):
            raise TypeError(f"{name} must be a finite non-negative number")
        if isinstance(tolerance, float) and not math.isfinite(tolerance):
            raise ValueError(f"{name} must be a finite non-negative number")
        if tolerance < 0:
            raise ValueError(f"{name} must be a finite non-negative number")
    if _is_nan(left) or _is_nan(right):
        return False
    if _is_infinite(left) or _is_infinite(right):
        return left == right
    left_decimal = _as_decimal(left)
    right_decimal = _as_decimal(right)
    tolerance = _as_decimal(atol) + _as_decimal(rtol) * max(
        abs(left_decimal), abs(right_decimal)
    )
    return abs(left_decimal - right_decimal) <= tolerance


def _is_nan(value: float | int) -> bool:
    return isinstance(value, float) and math.isnan(value)


def _is_infinite(value: float | int) -> bool:
    return isinstance(value, float) and math.isinf(value)


def _as_decimal(value: float | int) -> Decimal:
    if type(value) is int:
        return Decimal(value)
    if type(value) is float:
        return Decimal(repr(value))
    raise TypeError("numbers_equal operands must be float or int")


def _require_numeric_operand(value: Any, name: str) -> None:
    if type(value) not in (int, float):
        raise TypeError(f"{name} operand must be int or float")


numeric_equal = numbers_equal


__all__ = [
    "CanonicalJSONError",
    "canonical_json_v1",
    "numeric_equal",
    "numbers_equal",
    "sha256_canonical",
]
