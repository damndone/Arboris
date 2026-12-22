"""Shared import identity for existing clients."""
import sys

from ..services import workflow_timing

sys.modules[__name__] = workflow_timing
