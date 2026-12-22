"""Preserve the historical import identity for workbench.notebook.evidence."""
import sys

from workbench.notebook import evidence

sys.modules[__name__] = evidence
