"""Preserve the historical import identity for workbench.notebook.workflow_artifacts."""
import sys

from workbench.notebook import workflow_artifacts

sys.modules[__name__] = workflow_artifacts
