"""Preserve the historical import identity for workbench.notebook.trace."""
import sys

from workbench.notebook import trace

sys.modules[__name__] = trace
