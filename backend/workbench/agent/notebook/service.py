"""Preserve the historical import identity for workbench.notebook.service."""
import sys

from workbench.notebook import service

sys.modules[__name__] = service
