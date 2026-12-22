"""Preserve the historical import identity for workbench.notebook.store."""
import sys

from workbench.notebook import store

sys.modules[__name__] = store
