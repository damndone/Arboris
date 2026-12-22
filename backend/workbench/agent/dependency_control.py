"""Shared import identity for existing clients."""
import sys

from ..capability_factory import dependency_control

sys.modules[__name__] = dependency_control
