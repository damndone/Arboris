"""Preserve the historical import identity for workbench.notebook.proposal."""
import sys

from workbench.notebook import proposal

sys.modules[__name__] = proposal
