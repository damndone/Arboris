"""Shared import identity for existing clients."""
import sys

from ..identity import business_identity

sys.modules[__name__] = business_identity
