"""Compatibility import for the Workbench contract."""
import sys

from ..contracts.workflow import recipes

sys.modules[__name__] = recipes
