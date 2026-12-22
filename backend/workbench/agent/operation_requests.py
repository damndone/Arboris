"""Preserve the historical import identity for workbench.services.operation_requests."""
import sys

from workbench.services import operation_requests

sys.modules[__name__] = operation_requests
