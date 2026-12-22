"""Compatibility import for the Workbench contract."""
import sys

from ...contracts.workflow import arma_garch

sys.modules[__name__] = arma_garch
