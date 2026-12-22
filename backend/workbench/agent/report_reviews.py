"""Preserve the historical import identity for workbench.services.report_reviews."""
import sys

from workbench.services import report_reviews

sys.modules[__name__] = report_reviews
