"""Shared import identity for existing clients."""
import sys

from ..services import operation_schemas

sys.modules[__name__] = operation_schemas
