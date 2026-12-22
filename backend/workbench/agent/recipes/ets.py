"""Compatibility import for the Workbench contract."""
import sys

from ...contracts.workflow import ets

sys.modules[__name__] = ets
