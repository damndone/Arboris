"""Preserve the historical import identity for workbench.services.specification_curves."""
import sys

from workbench.services import specification_curves

sys.modules[__name__] = specification_curves
