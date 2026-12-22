"""Preserve the historical import identity for workbench.notebook.artifacts."""
import sys

from workbench.notebook import artifacts

sys.modules[__name__] = artifacts
