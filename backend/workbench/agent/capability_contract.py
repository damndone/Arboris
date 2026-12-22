"""Shared import identity for existing clients."""
import sys

from ..services import capability_contract

sys.modules[__name__] = capability_contract
