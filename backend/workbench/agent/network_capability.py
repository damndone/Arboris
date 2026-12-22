"""Historic import names share the exact Workbench implementation and live registry."""
import sys

from ..services import network_capability

sys.modules[__name__] = network_capability
