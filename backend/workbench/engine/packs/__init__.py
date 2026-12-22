"""Declarative bootstrap seam for future model packs."""

from .loader import PackDeclaration, bootstrap_builtin_packs, load_declared_packs

ETS_RESULT_ID = "ets_1"
ARMA_GARCH_RESULT_ID = "arma_garch_1"

__all__ = ["ETS_RESULT_ID", "ARMA_GARCH_RESULT_ID", "PackDeclaration", "bootstrap_builtin_packs", "load_declared_packs"]
