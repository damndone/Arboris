"""Shared import identity for existing clients."""
import sys

from ..repository import operation_records

sys.modules[__name__] = operation_records
