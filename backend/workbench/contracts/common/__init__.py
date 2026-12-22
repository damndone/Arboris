"""Common primitives for versioned Workbench contracts."""

from collections.abc import Iterable
from typing import Any

from .envelope import ContractError, PacketEnvelope, freeze_json, thaw_json

__all__ = ["ContractError", "PacketEnvelope", "freeze_json", "thaw_json", "closed_object", "artifact_ref_schema"]


def closed_object(properties: dict[str, Any], *, required: Iterable[str] | None = None) -> dict[str, Any]:
    """Require every property unless the caller declares a subset."""
    return {"type": "object", "required": list(properties if required is None else required),
            "properties": properties, "additionalProperties": False}


def artifact_ref_schema() -> dict[str, Any]:
    return closed_object({key: {"type": "string", "minLength": 1, "maxLength": 200}
                          for key in ("run_id", "artifact_id")})
