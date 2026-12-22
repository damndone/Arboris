from importlib import import_module
from importlib.util import find_spec
import os


__version__ = "0.1.0"


def _agent_enabled():
    setting = os.environ.get("WORKBENCH_AGENT_ENABLED")
    if setting is None:
        return all(find_spec(f"{__name__}.{package}") is not None for package in ("agent", "llm"))
    if setting not in {"0", "1"}:
        raise ValueError("Set WORKBENCH_AGENT_ENABLED to 0 or 1, or leave it unset for automatic discovery.")
    return setting == "1"


AGENT_ENABLED = _agent_enabled()


def package_exports(namespace, owners):
    package = namespace["__name__"]

    def resolve(name):
        if name not in owners:
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        value = getattr(import_module(owners[name], package), name)
        namespace[name] = value
        return value

    def public_names():
        return sorted(set(namespace).union(owners))

    return list(owners), resolve, public_names
