"""Compatibility import for the Workbench contract."""
import sys

from ...contracts.workflow import arma_garch_vocabulary

sys.modules[__name__] = arma_garch_vocabulary
