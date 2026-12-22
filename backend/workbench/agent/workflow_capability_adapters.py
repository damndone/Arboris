"""Historic import names share the exact Workbench implementation and live registry."""
import sys

from ..services import workflow_capability_adapters

sys.modules[__name__] = workflow_capability_adapters
