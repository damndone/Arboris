"""Preserve the historical import identity for workbench.notebook.recommendation."""
import sys

from workbench.notebook import recommendation

sys.modules[__name__] = recommendation
