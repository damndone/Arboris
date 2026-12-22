"""Shared import identity for existing clients."""
import sys

from ..services import extension_runtime

sys.modules[__name__] = extension_runtime
