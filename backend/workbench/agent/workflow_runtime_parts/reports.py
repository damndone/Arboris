"""Shared import identity for existing clients."""
import sys

from ...services.workflow_runtime_parts import reports

sys.modules[__name__] = reports
