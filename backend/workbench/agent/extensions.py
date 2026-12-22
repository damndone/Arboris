"""Shared import identity for existing clients."""
import sys

from ..services import extensions

sys.modules[__name__] = extensions
