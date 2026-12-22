"""Preserve module identity for clients of the original workflow registry."""
import sys

from ...contracts.workflow import contracts, declarations, graph, proposal, registry, signature, validation, vocabulary

for _part in (contracts, declarations, graph, proposal, registry, signature, validation, vocabulary):
    sys.modules[__name__ + "." + _part.__name__.rsplit(".", 1)[1]] = _part
