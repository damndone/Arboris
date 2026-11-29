"""Versioned numerical kernels. Only fully admitted product families enter FITTERS."""

FITTERS = {}


def _poisson_fit_for(ctx):
    if ctx.artifacts.get("_estimation_engine") != "v2":
        return None
    from .poisson_product import resolve_poisson

    return resolve_poisson(ctx)


FITTER_RESOLVERS = {"poisson": _poisson_fit_for}
