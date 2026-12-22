"""Preserve the historical import identity for workbench.notebook.materialization."""
import sys

from workbench.notebook import materialization

sys.modules[__name__] = materialization
