"""Shared import identity for existing clients."""
import sys

from ...services.workflow_runtime_parts import models

sys.modules[__name__] = models
