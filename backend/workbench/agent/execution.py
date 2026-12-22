"""Shared import identity for existing clients."""
import sys

from ..services import operation_execution

sys.modules[__name__] = operation_execution
