"""Preserve the historical import identity for workbench.notebook.lifecycle."""
import sys

from workbench.notebook import lifecycle

sys.modules[__name__] = lifecycle
