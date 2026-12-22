"""Shared import identity for existing clients."""
import sys

from ..services import workflow_runtime

sys.modules[__name__] = workflow_runtime
