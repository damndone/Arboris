"""The correction a schema implies when one value is sent where it declares a list of such values."""

from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator


def list_form_hint(error: Any) -> str | None:
    """``write ["educ"]`` when the field's own schema would accept the sent value wrapped in a list.

    Only a scalar is wrapped, only for a field whose type admits an array, and only when the wrapped value
    passes that field's schema, so the hint is never a second wrong answer. A field schema that refers
    elsewhere ($ref) is not checked in isolation and gets no hint.
    """
    if error.validator != "type" or not isinstance(error.schema, dict):
        return None
    expected = error.validator_value
    if "array" not in (expected if isinstance(expected, list) else [expected]):
        return None
    if error.instance is None or isinstance(error.instance, (list, dict)):
        return None
    if any(marker in json.dumps(error.schema) for marker in ('"$ref"', '"$dynamicRef"')):
        return None
    wrapped = [error.instance]
    if next(Draft202012Validator(error.schema).iter_errors(wrapped), None) is not None:
        return None
    return f"write {json.dumps(wrapped, ensure_ascii=False)}"
