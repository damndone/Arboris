"""Typed, fail-closed adapters for the frozen P7 statistical packs.

Workflow specs carry server-owned column bindings and an explicit policy
object.  Adapters turn those bindings into the frozen pack APIs; they never
accept Agent-supplied code, paths, callbacks, or raw replacement frames.
"""

from __future__ import annotations

from .handlers import (  # noqa: F401
    P7_FAMILY_ADAPTERS, P7_FAMILY_HANDLER_MAPS, P7FamilyAdapter, P7OperationHandler,
    P7PackAdapterError, build_p7_family_handler_maps, p7_family_adapter, __all__,
)
