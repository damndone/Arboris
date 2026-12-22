"""Shared import identity for existing clients."""
import sys

from ..services import research_requirements

sys.modules[__name__] = research_requirements
