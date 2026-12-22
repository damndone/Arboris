"""Preserve the historical import identity for workbench.repository.notebooks."""
import sys

from workbench.repository import notebooks

sys.modules[__name__] = notebooks
