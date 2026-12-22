"""Shared import identity for existing clients."""
import sys

from ..repository import session_events

sys.modules[__name__] = session_events
