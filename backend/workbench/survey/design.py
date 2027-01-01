"""The design side of the composition.

A `SurveyDesign` describes how the sample was drawn -- strata, primary sampling
units, weights, finite population correction, the single-PSU policy and an
optional subpopulation.  It knows nothing about estimators, and estimators know
nothing about it; the engine joins them.

The subpopulation is the sharpest edge here.  Restricting the *design* keeps the
full variance structure, while filtering the rows first silently discards it and
understates the standard error -- the coefficients come out identical, so nothing
about the result looks wrong.  Stata warns about exactly this (`subpop()` versus
`if`), and the fixture backing these paths is built so the two genuinely differ.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from numbers import Real
from typing import Any

import numpy as np
import pandas as pd

from ..contracts.model.result_versions import fit_policy
from ..data_v2 import all_nonnegative_integers, stable_groups
from .errors import SurveyEngineError
from .estimator import VARIANCE_METHOD_REQUIREMENTS, EstimatorSpec, missing_capabilities

from .declarations import DF_CONVENTIONS, LONELY_PSU_POLICIES, REPLICATE_TYPES


def recorded_df_convention(packet: Mapping[str, Any]) -> tuple[str, Any]:
    """The convention a result's `survey_design` block used, and its t df.

    Results from before v1.8.10 carry no convention: they used R survey's
    degf - p + 1, recorded as residual_degf.
    """
    convention = packet.get("df_convention") or "design_minus_p"
    df = packet.get("inference_degf")
    if df is None:
        df = packet.get("degf") if convention == "design" else packet.get("residual_degf")
    return convention, df


@dataclass(frozen=True)
class DesignEffects:
    deff: float | None
    kish_n_eff: float
    n_obs: int
    mean: float
    standard_error: float


@dataclass
class SurveyDesign:
    frame: pd.DataFrame
    weight: str | None
    strata: str | None = None
    psu: str | None = None
    fpc: str | None = None
    lonely_psu: str = "fail"
    subpop: str | None = None
    replicate_type: str | None = None
    replicate_weight_columns: list[str] = field(default_factory=list)
    #: Optional balanced set for BRR.  BRR's answer depends on this choice, so
    #: comparing against another implementation means fixing the same set.
    hadamard_matrix: list[list[int]] | None = None

    def __post_init__(self) -> None:
        if self.fpc is not None and (not isinstance(self.fpc, str) or not self.fpc.strip()):
            raise SurveyEngineError(
                "SURVEY_FPC_COLUMN_INVALID", "FPC requires one nonempty column name"
            )
        if self.lonely_psu not in LONELY_PSU_POLICIES:
            raise SurveyEngineError(
                "SURVEY_LONELY_PSU_POLICY_INVALID",
                f"unknown policy {self.lonely_psu!r}",
                allowed=list(LONELY_PSU_POLICIES),
            )
        if self.replicate_type is not None and self.replicate_type not in REPLICATE_TYPES:
            raise SurveyEngineError(
                "SURVEY_REPLICATE_TYPE_INVALID",
                f"unknown replicate type {self.replicate_type!r}",
                allowed=list(REPLICATE_TYPES),
            )
        for column in filter(None, (self.weight, self.strata, self.psu, self.fpc)):
            if column not in self.frame.columns:
                raise SurveyEngineError(
                    "SURVEY_DESIGN_COLUMN_MISSING",
                    f"Design column {column!r} is missing. Check the column name or select an existing column."
                )
        if self.replicate_type == "provided" and not self.replicate_weight_columns:
            raise SurveyEngineError(
                "SURVEY_REPLICATE_WEIGHTS_MISSING",
                "replicate_type='provided' requires replicate_weight_columns",
            )
        self._fpc_fractions()

    def _fpc_fractions(self) -> dict[str, float]:
        """Validate a single-stage FPC against the full, unfiltered design.

        All values in [0, 1] denote sampling fractions; all values greater
        than one denote integer population PSU counts. Units cannot be mixed.
        Revalidate on use because the caller retains the mutable DataFrame.
        """
        if self.fpc is None:
            return {}
        if not isinstance(self.fpc, str) or not self.fpc.strip():
            raise SurveyEngineError("SURVEY_FPC_COLUMN_INVALID", "FPC requires one nonempty column name")
        if self.replicate_type is not None or self.replicate_weight_columns:
            raise SurveyEngineError(
                "SURVEY_FPC_REPLICATE_UNSUPPORTED", "FPC cannot be combined with a replicate design"
            )
        if self.fpc not in self.frame.columns:
            raise SurveyEngineError("SURVEY_DESIGN_COLUMN_MISSING", f"column {self.fpc!r} is not in the frame")
        column = self.frame[self.fpc]
        if not isinstance(column, pd.Series) or column.empty:
            raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC requires one nonempty numeric column")
        if isinstance(column.dtype, np.dtype) and column.dtype.kind in "iuf":
            raw = column.to_numpy(copy=False)
        else:
            raw = column.tolist()
            if any(isinstance(value, (bool, np.bool_)) or not isinstance(value, Real) for value in raw):
                raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC values must be real numbers, not booleans or strings")
        try:
            values = np.asarray(raw, dtype=float)
        except (OverflowError, ValueError) as exc:
            raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC values must be finite real numbers") from exc
        smallest, largest = values.min(), values.max()
        if not np.isfinite(smallest) or not np.isfinite(largest) or smallest < 0:
            raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC values must be finite, nonmissing and nonnegative")
        fractions = bool(largest <= 1)
        if not fractions and smallest <= 1:
            raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC mixes sampling fractions and population counts")
        if not fractions and not all_nonnegative_integers(values):
            raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC population counts must be integers")
        strata = self._stratum_key.to_numpy()
        counts = self.psu_counts()
        result = {}
        for stratum, rows in stable_groups(strata):
            group = values[rows]
            if not np.all(group == group[0]):
                raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC must be constant within each stratum", stratum=str(stratum))
            value = float(group[0])
            n_h = int(counts.loc[stratum])
            if not fractions and value < n_h:
                raise SurveyEngineError("SURVEY_FPC_INVALID", "FPC population is smaller than the full-design PSU count", stratum=str(stratum), sampled_psus=n_h)
            result[str(stratum)] = value if fractions else n_h / value
        return result

    def refuse_missing_values(self) -> None:
        """Every row needs a stratum, a unit and a weight. A blank one would count as a unit of its own."""
        for column in dict.fromkeys(filter(None, (self.strata, self.psu, self.weight))):
            values = self.frame[column]
            blank = [value for value in values.dropna().unique() if isinstance(value, str) and not value.strip()]
            if missing := int((values.isna() | values.isin(blank)).sum()):
                raise SurveyEngineError(
                    "SURVEY_DESIGN_VALUES_MISSING",
                    f"{missing} {'row has' if missing == 1 else 'rows have'} no value in {column!r}, and the design needs one "
                    "in every row; fill it in or leave out the rows without one",
                    column=column, rows=missing,
                )

    def check_weights(self, name: str, *, replicate: bool = False) -> None:
        values = pd.to_numeric(self.frame[name], errors="coerce").to_numpy(dtype=float)
        invalid = ~np.isfinite(values) | (values < 0 if replicate else values <= 0)
        if invalid.any() or not (values > 0).any():
            rule = "nonnegative with at least one positive value" if replicate else "positive"
            count = int(invalid.sum()) or len(values)
            raise SurveyEngineError(
                "SURVEY_WEIGHT_INVALID",
                f"Weight {name!r} must be finite and {rule}. Check {count} {'row' if count == 1 else 'rows'} "
                "and use the corresponding sampling or replicate weights.",
                column=name,
            )

    # -- structure ---------------------------------------------------------

    @property
    def weights(self) -> np.ndarray:
        if self.weight is None:
            return np.ones(len(self.frame), dtype=float)
        return self.frame[self.weight].to_numpy(dtype=float)

    @property
    def _stratum_key(self) -> pd.Series:
        if self.strata is None:
            return pd.Series(["__all__"] * len(self.frame), index=self.frame.index)
        values = self.frame[self.strata]
        labels = values.astype(str)
        if fit_policy() >= 7 and values.dtype.kind == "O" and values.nunique() > labels.nunique():
            raise SurveyEngineError("SURVEY_STRATUM_AMBIGUOUS",
                                    f"Stratum {self.strata!r} has ambiguous labels. "
                                    "Recode them to distinct text or numeric values.")
        return labels

    @property
    def _psu_key(self) -> pd.Series:
        if self.psu is None:
            # No clustering: every observation is its own PSU.
            return pd.Series([f"__obs{i}" for i in range(len(self.frame))], index=self.frame.index)
        if fit_policy() >= 7:
            units = self.frame[self.psu]
            return units.groupby([self._stratum_key, units], observed=True, dropna=False, sort=True).ngroup()
        return self._stratum_key + "||" + self.frame[self.psu].astype(str)

    @property
    def n_obs(self) -> int:
        return int(len(self.frame))

    @property
    def n_strata(self) -> int:
        return int(self.n_obs > 0) if self.strata is None else int(self._stratum_key.nunique())

    @property
    def n_psu(self) -> int:
        return self.n_obs if self.psu is None else int(self._psu_key.nunique())

    @property
    def degf(self) -> int:
        return self.n_psu - self.n_strata

    def psu_counts(self) -> pd.Series:
        strata = self._stratum_key
        if self.psu is None:
            return strata.groupby(strata).size().rename(None)
        return self._psu_key.groupby(strata).nunique()

    # -- composition -------------------------------------------------------

    def supported_variance_methods(self, spec: EstimatorSpec) -> dict[str, bool]:
        """Derived from declared capabilities -- never from a family lookup."""
        return {
            method: not missing_capabilities(spec, method)
            for method in VARIANCE_METHOD_REQUIREMENTS
        }

    # -- subpopulation -----------------------------------------------------

    def subpop_mask(self) -> np.ndarray:
        if not self.subpop:
            return np.ones(len(self.frame), dtype=bool)
        from .domain import domain_mask

        return domain_mask(self.subpop, self.frame)

    # -- design effect -----------------------------------------------------

    def design_effects(self, column: str) -> DesignEffects:
        """DEFF, DEFT and the Kish effective sample size.

        Reported by default rather than on request: a user who does not know to
        ask is exactly the user for whom `DEFF = 1.7` -- 200 observations behaving
        like 168 -- changes how much the result can carry.
        """
        if column not in self.frame.columns:
            raise SurveyEngineError(
                "SURVEY_DESIGN_COLUMN_MISSING", f"column {column!r} is not in the frame"
            )
        mask = self.subpop_mask()
        values = self.frame.loc[mask, column].to_numpy(dtype=float)
        w = self.weights[mask]

        total = w.sum()
        mean = float((w * values).sum() / total)

        # Design variance of the weighted mean via its influence contributions.
        infl = w * (values - mean) / total
        var_design = float(self._design_variance(infl[:, None], mask=mask)[0, 0])

        # The simple-random-sampling reference carries a finite-population
        # correction in which the summed weights stand in for the population
        # size:  vsrs = S^2 * (N - n) / (N * n),  N = sum(w), n = observations.
        # Dividing the weighted variance by an effective sample size instead is
        # the intuitive guess and lands about 9% low, which looks plausible
        # enough on screen to go unquestioned.
        # The population variance estimate is itself design-based: a weighted
        # *mean* of squared deviations, corrected by n/(n-1) on the observation
        # count -- not by the summed weights.  Dividing by (sum(w) - 1) is the
        # natural-looking alternative and lands about 1% out, close enough to
        # read as rounding.
        n_obs = int(mask.sum())
        s2 = float((w * (values - mean) ** 2).sum() / total) * n_obs / (n_obs - 1)
        var_srs = s2 * (total - n_obs) / (total * n_obs)

        # Kish's effective sample size is a separate, weight-only summary: how
        # many equally-weighted observations this sample behaves like.
        n_eff = float(total**2 / (w**2).sum())

        return DesignEffects(
            deff=var_design / var_srs if var_srs > 0 or fit_policy() < 2 else None,
            kish_n_eff=n_eff,
            n_obs=int(mask.sum()),
            mean=mean,
            standard_error=float(np.sqrt(var_design)),
        )

    # -- linearization -----------------------------------------------------

    def _design_variance(self, contributions: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
        """Single-stage stratified variance of influence contributions.

            V = sum_h (1-f_h) n_h/(n_h-1) sum_i (u_hi-ubar_h)(u_hi-ubar_h)'

        Contributions outside the subpopulation are zeroed rather than dropped:
        that is precisely what keeps a subpopulation analysis honest, because the
        PSUs and strata they belong to still shape the variance.
        """
        fractions = self._fpc_fractions()
        contrib = np.asarray(contributions, dtype=float)
        if mask is not None:
            full = np.zeros((len(self.frame), contrib.shape[1]), dtype=float)
            full[mask] = contrib
            contrib = full

        strata = self._stratum_key.to_numpy()
        psu = self._psu_key.to_numpy() if self.psu is not None else None
        p = contrib.shape[1]
        if len(contrib) != len(strata):
            raise IndexError("survey contributions must have one row per observation")

        # First pass: PSU-level sums per stratum.  The lonely-PSU policies need
        # information from the whole design (the grand mean, or the average of
        # the well-behaved strata), so nothing can be decided stratum by stratum
        # in a single sweep.
        per_stratum: dict[str, np.ndarray] = {}
        for stratum, rows in stable_groups(strata):
            if not len(rows):
                per_stratum[str(stratum)] = np.empty(0)
            elif psu is None:
                per_stratum[str(stratum)] = contrib[rows, None, :].sum(axis=1)
            else:
                per_stratum[str(stratum)] = np.array([
                    contrib[rows[within]].sum(axis=0) for _, within in stable_groups(psu[rows])
                ])

        healthy = {h: u for h, u in per_stratum.items() if len(u) >= 2}
        lonely = [h for h, u in per_stratum.items() if len(u) < 2 and fractions.get(h, 0.) != 1.]

        if lonely and self.lonely_psu == "fail":
            raise SurveyEngineError(
                "SURVEY_LONELY_PSU",
                f"single-PSU stratum: {', '.join(sorted(lonely))}. Check the stratum and PSU columns "
                "or choose a survey_lonely_psu policy appropriate for the design.",
                strata=sorted(lonely),
                policies=[policy for policy in LONELY_PSU_POLICIES if policy != "fail"],
            )

        total = np.zeros((p, p), dtype=float)
        for h, u in healthy.items():
            n_h = len(u)
            centered = u - u.mean(axis=0)
            total += (1 - fractions.get(h, 0.)) * (n_h / (n_h - 1)) * (centered.T @ centered)

        if not lonely:
            return total

        if self.lonely_psu in ("remove", "certainty"):
            # Self-representing: the stratum contributes no sampling variance.
            return total

        if self.lonely_psu == "adjust":
            # Centre at the grand mean of all PSU totals rather than at the
            # stratum mean, which is undefined with one unit.
            all_u = np.vstack(list(per_stratum.values()))
            grand = all_u.mean(axis=0)
            for h in lonely:
                centered = per_stratum[h] - grand
                total += (1 - fractions.get(h, 0.)) * (centered.T @ centered)
            return total

        if self.lonely_psu == "average":
            # Borrow the mean per-stratum variance from the strata that have one.
            if healthy:
                contributions = []
                for h, u in healthy.items():
                    n_h = len(u)
                    centered = u - u.mean(axis=0)
                    # Borrow the mean of actual, already FPC-corrected stratum
                    # variances, as R survey's existing average policy does.
                    contributions.append((1 - fractions.get(h, 0.)) * (n_h / (n_h - 1)) * (centered.T @ centered))
                total += np.mean(contributions, axis=0) * len(lonely)
            return total

        raise SurveyEngineError("SURVEY_LONELY_PSU_POLICY_INVALID", self.lonely_psu)
