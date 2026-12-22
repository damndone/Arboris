"""Shared import identity for existing clients."""
import sys

from ..repository import sessions

sys.modules[__name__] = sessions
