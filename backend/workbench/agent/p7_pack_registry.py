"""Existing extensions mutate the live Workbench registry through this module name."""
import sys

from ..services import pack_registry

sys.modules[__name__] = pack_registry
