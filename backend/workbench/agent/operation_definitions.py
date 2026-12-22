"""Shared import identity for existing clients."""
import sys

from ..services import operation_definitions

sys.modules[__name__] = operation_definitions
