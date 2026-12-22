"""Shared import identity for existing clients."""
import sys

from ..repository import risk

sys.modules[__name__] = risk
