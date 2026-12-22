"""Preserve the historical import identity for workbench.notebook.errors."""
import sys

from workbench.notebook import errors

sys.modules[__name__] = errors
