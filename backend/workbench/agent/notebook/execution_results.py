"""Preserve the historical import identity for workbench.notebook.execution_results."""
import sys

from workbench.notebook import execution_results

sys.modules[__name__] = execution_results
