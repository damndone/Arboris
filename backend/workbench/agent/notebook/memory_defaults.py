"""Preserve the historical import identity for workbench.notebook.memory_defaults."""
import sys

from workbench.notebook import memory_defaults

sys.modules[__name__] = memory_defaults
