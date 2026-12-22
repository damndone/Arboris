"""The single family inventory used by pack schemas and execution handlers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, TypeAlias

from workbench.contracts.model.categorical import (
    CATEGORICAL_CONTRACT,
    CATEGORICAL_OPERATION_IDS,
)
from workbench.contracts.model.glm_extensions import (
    GLM_EXTENSION_CONTRACT,
    GLM_EXTENSION_OPERATION_IDS,
)
from workbench.contracts.model.iv_gmm import IV_GMM_CONTRACT, IV_GMM_OPERATION_IDS
from workbench.contracts.model.matching import MATCHING_CONTRACT, MATCHING_OPERATION_IDS
from workbench.contracts.treatment_effects import TREATMENT_EFFECTS_CONTRACT, TREATMENT_EFFECTS_OPERATION_IDS
from workbench.contracts.model.meta_analysis import (
    META_ANALYSIS_CONTRACT,
    META_ANALYSIS_OPERATION_IDS,
)
from workbench.contracts.model.missing_data import (
    MISSING_DATA_CONTRACT,
    MISSING_DATA_OPERATION_IDS,
)
from workbench.contracts.model.model_diagnostics import (
    MODEL_DIAGNOSTICS_CONTRACT,
    MODEL_DIAGNOSTICS_OPERATION_IDS,
)
from workbench.contracts.model.multiple_comparisons import (
    MULTIPLE_COMPARISONS_CONTRACT,
    MULTIPLE_COMPARISONS_OPERATION_IDS,
)
from workbench.contracts.model.multivariate import (
    MULTIVARIATE_CONTRACT,
    MULTIVARIATE_ALL_OPERATION_IDS,
)
from workbench.contracts.model.nonparametric import (
    NONPARAMETRIC_CONTRACT,
    NONPARAMETRIC_OPERATION_IDS,
)
from workbench.contracts.model.power_analysis import (
    POWER_ANALYSIS_CONTRACT,
    POWER_ANALYSIS_OPERATION_IDS,
)
from workbench.contracts.model.repeated_measures_anova import (
    REPEATED_MEASURES_ANOVA_CONTRACT,
    REPEATED_MEASURES_ANOVA_OPERATION_IDS,
)
from workbench.contracts.model.resampling import (
    RESAMPLING_CONTRACT,
    RESAMPLING_OPERATION_IDS,
)
from workbench.contracts.model.roc_diagnostics import (
    ROC_DIAGNOSTICS_CONTRACT,
    ROC_DIAGNOSTICS_OPERATION_IDS,
)
from workbench.contracts.model.spatial_statistics import (
    SPATIAL_STATISTICS_CONTRACT,
    SPATIAL_STATISTICS_OPERATION_IDS,
)
from workbench.contracts.model.survival_analysis import (
    SURVIVAL_ANALYSIS_CONTRACT,
    SURVIVAL_ANALYSIS_OPERATION_IDS,
)
from workbench.contracts.model.synthetic_control import (
    SYNTHETIC_CONTROL_CONTRACT,
    SYNTHETIC_CONTROL_OPERATION_IDS,
)
from workbench.contracts.model.time_series_pack import (
    TIME_SERIES_PACK_CONTRACT,
    TIME_SERIES_PACK_OPERATION_IDS,
)


InputMode: TypeAlias = Literal["frame", "typed"]


class P7PackRegistryError(ValueError):
    """Raised when a frozen declaration has an unsafe registry projection."""


@dataclass(frozen=True)
class P7FamilyDeclaration:
    """A pack-family declaration whose operation values come from its contract."""

    pack_family: str
    operation_ids: frozenset[str]
    input_mode: InputMode
    result_contract: str
    consumes_input_frame: bool = True
    option_column_fields: tuple[str, ...] = ()
    source_fields: tuple[str, ...] = ()
    source_binding: Callable | None = None

    def __post_init__(self) -> None:
        if not self.pack_family or not self.operation_ids or not self.result_contract:
            raise P7PackRegistryError("P7 family declarations must not be empty")
        if any(not isinstance(value, str) or not value for value in self.operation_ids):
            raise P7PackRegistryError(
                f"P7 family {self.pack_family!r} contains an invalid operation_id"
            )


def _panel_assignment(frame, bindings, options):
    from ..research_contracts import P7PackAdapterError, synthetic_assignment

    outcomes = bindings.get("outcomes")
    if not isinstance(outcomes, list) or not all(isinstance(name, str) and name for name in outcomes):
        raise P7PackAdapterError("Bind an outcome column before resolving panel assignments.")
    return synthetic_assignment(frame, outcomes, options)


P7_FAMILY_DECLARATIONS: tuple[P7FamilyDeclaration, ...] = (
    P7FamilyDeclaration(
        "categorical", CATEGORICAL_OPERATION_IDS, "typed", CATEGORICAL_CONTRACT
    ),
    P7FamilyDeclaration(
        "glm_extensions",
        frozenset(GLM_EXTENSION_OPERATION_IDS),
        "frame",
        GLM_EXTENSION_CONTRACT,
    ),
    P7FamilyDeclaration("iv_gmm", IV_GMM_OPERATION_IDS, "typed", IV_GMM_CONTRACT),
    P7FamilyDeclaration("matching", MATCHING_OPERATION_IDS, "frame", MATCHING_CONTRACT),
    P7FamilyDeclaration("treatment_effects", TREATMENT_EFFECTS_OPERATION_IDS, "frame", TREATMENT_EFFECTS_CONTRACT),
    P7FamilyDeclaration(
        "meta_analysis", META_ANALYSIS_OPERATION_IDS, "typed", META_ANALYSIS_CONTRACT
    ),
    P7FamilyDeclaration(
        "missing_data", MISSING_DATA_OPERATION_IDS, "frame", MISSING_DATA_CONTRACT
    ),
    P7FamilyDeclaration(
        "model_diagnostics",
        MODEL_DIAGNOSTICS_OPERATION_IDS,
        "typed",
        MODEL_DIAGNOSTICS_CONTRACT,
    ),
    P7FamilyDeclaration(
        "multiple_comparisons",
        MULTIPLE_COMPARISONS_OPERATION_IDS,
        "typed",
        MULTIPLE_COMPARISONS_CONTRACT,
    ),
    P7FamilyDeclaration(
        "multivariate", MULTIVARIATE_ALL_OPERATION_IDS, "frame", MULTIVARIATE_CONTRACT
    ),
    P7FamilyDeclaration(
        "nonparametric", NONPARAMETRIC_OPERATION_IDS, "typed", NONPARAMETRIC_CONTRACT
    ),
    P7FamilyDeclaration(
        "power_analysis",
        POWER_ANALYSIS_OPERATION_IDS,
        "typed",
        POWER_ANALYSIS_CONTRACT,
        False,
    ),
    P7FamilyDeclaration(
        "repeated_measures_anova",
        REPEATED_MEASURES_ANOVA_OPERATION_IDS,
        "frame",
        REPEATED_MEASURES_ANOVA_CONTRACT,
    ),
    P7FamilyDeclaration(
        "resampling", RESAMPLING_OPERATION_IDS, "typed", RESAMPLING_CONTRACT
    ),
    P7FamilyDeclaration(
        "roc_diagnostics", ROC_DIAGNOSTICS_OPERATION_IDS, "frame", ROC_DIAGNOSTICS_CONTRACT
    ),
    P7FamilyDeclaration(
        "spatial_statistics",
        SPATIAL_STATISTICS_OPERATION_IDS,
        "typed",
        SPATIAL_STATISTICS_CONTRACT,
    ),
    P7FamilyDeclaration(
        "survival_analysis",
        SURVIVAL_ANALYSIS_OPERATION_IDS,
        "frame",
        SURVIVAL_ANALYSIS_CONTRACT,
    ),
    P7FamilyDeclaration(
        "synthetic_control",
        SYNTHETIC_CONTROL_OPERATION_IDS,
        "typed",
        SYNTHETIC_CONTROL_CONTRACT,
        option_column_fields=("unit_column", "time_column", "treated_indicator_column", "post_indicator_column"),
        source_fields=("treated_unit", "pre_periods", "post_periods"), source_binding=_panel_assignment,
    ),
    P7FamilyDeclaration(
        "time_series", TIME_SERIES_PACK_OPERATION_IDS, "frame", TIME_SERIES_PACK_CONTRACT
    ),
)
