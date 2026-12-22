from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ImputationMethod:
    key: str
    label: str
    description: str = ""


IMPUTATION_REGISTRY: dict[str, ImputationMethod] = {}


def imputation_settings(request, default_method, default_m):
    if isinstance(request, dict):
        return request.get("method"), request.get("m", default_m)
    return default_method, default_m


def register_imputation_method(method: ImputationMethod) -> None:
    IMPUTATION_REGISTRY[method.key] = method


def registered_imputation_methods() -> tuple[ImputationMethod, ...]:
    """Every declared method, in key order.

    The stage module that declares the methods is loaded here, so a reader never depends on
    another module having imported it first.
    """
    from importlib import import_module

    import_module("workbench.engine.stages.imputation")
    return tuple(sorted(IMPUTATION_REGISTRY.values(), key=lambda item: item.key))
