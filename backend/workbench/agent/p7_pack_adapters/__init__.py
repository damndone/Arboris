"""Preserve historical module identities for adapters and their extensions."""
import sys

from ...services.pack_adapters import (
    base, comparisons, diagnostics, handlers, models, multivariate, results, spatial_survival,
    synthetic_power, time_series,
    P7_FAMILY_ADAPTERS, P7_FAMILY_HANDLER_MAPS, P7FamilyAdapter, P7OperationHandler,
    P7PackAdapterError, build_p7_family_handler_maps, p7_family_adapter, __all__,
)

for _part in (base, comparisons, diagnostics, handlers, models, multivariate, results,
              spatial_survival, synthetic_power, time_series):
    sys.modules[__name__ + "." + _part.__name__.rsplit(".", 1)[1]] = _part
