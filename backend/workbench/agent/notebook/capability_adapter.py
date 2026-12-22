"""Preserve the historical import identity for workbench.notebook.operations."""
import sys

from workbench.notebook import operations

sys.modules[__name__] = operations
