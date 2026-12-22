"""Shared import identity for existing clients."""
import sys

from ..services import workflow

sys.modules[__name__] = workflow
