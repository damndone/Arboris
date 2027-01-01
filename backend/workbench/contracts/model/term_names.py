"""A published term must have a unique key in its own result table."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable

from .result_versions import fit_policy


def require_unique_terms(names: Iterable[object], *, error: Callable[[str], ValueError] = ValueError) -> None:
    if fit_policy() < 2:
        return
    repeated = [repr(name) for name, count in Counter(map(str, names)).items() if count > 1]
    if repeated:
        raise error(f"Repeated model term {', '.join(repeated)}. "
                    "Rename the conflicting column or outcome label so each estimate has a distinct name.")
