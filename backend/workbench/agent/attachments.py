"""Preserve the Agent attachment API on the Workbench implementation."""
import sys

from ..services import attachments

sys.modules[__name__] = attachments
