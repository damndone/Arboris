"""Shared import identity for existing clients."""
import sys

from ..repository import chains

sys.modules[__name__] = chains
