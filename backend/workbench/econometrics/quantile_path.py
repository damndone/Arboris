"""Certified SciPy HiGHS quantile fits and joint estimating-equation inference."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import linalg, optimize, stats
from statsmodels.regression.quantile_regression import QuantReg

from ..checks.fit_checks import undefined_columns
from ..contracts.model.quantile_regression import JOINT_COVARIANCE
from .normalize import retain_tail
from .fit_support import column_scales, far_from_one, linear_parameters, note_rescaled


@dataclass
class QuantilePoint:
    quantile: float
    params: pd.Series
    relative: np.ndarray
    loss: float
    basis: np.ndarray | None
    bandwidth: float | None
    reason: str | None
    model: QuantReg | None = None

    @property
    def resid(self):
        return self.model.endog - self.model.exog @ self.relative

    def covariance(self):
        if self.basis is None:
            return None
        return self.quantile * (1 - self.quantile) * (self.basis @ self.basis.T)

    @property
    def bse(self):
        matrix = self.covariance()
        return np.sqrt(np.diag(matrix)) if matrix is not None else np.full(len(self.params), np.nan)

    @property
    def pvalues(self):
        return 2 * stats.norm.sf(np.abs(self.params.to_numpy() / self.bse))

    def conf_int(self):
        return self.params.to_numpy()[:, None] + self.bse[:, None] * stats.norm.ppf([.025, .975])

    def metadata(self):
        result = {"loss": self.loss, "inference_method": JOINT_COVARIANCE, "bandwidth": self.bandwidth}
        if self.reason:
            result["inference_unavailable_reason"] = self.reason
        return result


def _solve(x, y, q, names):
    """Bounded dual variables encode the check-loss subgradient. Verify both sides of duality."""
    answer = optimize.linprog(-y, A_eq=x.T, b_eq=(1-q)*x.sum(axis=0), bounds=(0., 1.),
                              method="highs-ds", options={"primal_feasibility_tolerance": 1e-10,
                                                         "dual_feasibility_tolerance": 1e-10})
    error = ValueError(f"Cannot verify the quantile {q:g} optimum for {', '.join(names)}. "
                       "Check variation, use less extreme quantiles or express the variables in other units.")
    if not answer.success:
        raise error
    slope = -answer.eqlin.marginals
    residual = y - x @ slope
    on_plane = np.flatnonzero(np.abs(residual) <= 256 * np.finfo(float).eps * max(1, np.abs(slope).sum()))
    if len(on_plane) >= x.shape[1]:
        _, _, pivots = linalg.qr(x[on_plane].T, mode="economic", pivoting=True)
        basis = on_plane[pivots[:x.shape[1]]]
        if np.linalg.matrix_rank(x[basis]) == x.shape[1]:
            slope = np.linalg.solve(x[basis], y[basis])
            residual = y - x @ slope
    score = answer.x - (1-q)
    loss = float(residual @ np.where(residual >= 0, q, q-1))
    gap = loss - y @ score
    error_bound = 128 * np.finfo(float).eps * len(y)
    if (not np.isfinite(slope).all() or not np.isfinite(loss) or not abs(gap) <= error_bound
            or not np.max(np.abs(x.T @ score)) <= error_bound
            or not np.all((answer.x >= -1e-12) & (answer.x <= 1 + 1e-12))):
        raise error
    return slope, residual, loss


class QuantilePath:
    def __init__(self, target, exog, origins):
        self.names = list(exog.columns)
        self.offsets = [0, *(origins.get(name, 0) for name in self.names[1:])]
        self.outcome_origin = origins.get(target.name, 0)
        self.outcome_name = target.name
        self.model = QuantReg(target.to_numpy(dtype=float), exog)
        values = target.to_numpy(dtype=float)
        self.scale = float(column_scales(values))
        self.units = column_scales(exog)
        if (not np.isfinite(values).all() or not np.isfinite(self.scale)
                or not np.isfinite(self.units).all()):
            raise ValueError(f"Cannot represent {target.name} and {', '.join(self.names)}. "
                             "Check nonfinite observations and units.")
        self.y = values / self.scale
        self.x = exog.to_numpy(dtype=float) / self.units
        self.root = np.linalg.qr(self.x, mode="r").T
        if far_from_one(self.units):
            note_rescaled(self.names, self.units)

    def draw(self, indices, number):
        design = self.x[indices]
        undefined = undefined_columns(design[:, 1:], has_cut_points=True)
        if undefined:
            bad = ", ".join(self.names[k+1] for k in undefined)
            raise ValueError(f"Bootstrap draw {number} cannot identify {bad}. "
                             "Check sparse predictors or use the fit without bootstrap intervals.")
        return design, self.y[indices]

    def solve(self, q, draw=None):
        x, y = draw if draw is not None else (self.x, self.y)
        slope, residual, loss = _solve(x, y, q, self.names)
        relative = slope * self.scale / self.units
        params, transform = linear_parameters(relative, self.offsets, self.outcome_origin)
        if not np.isfinite(params).all() or not np.isfinite(loss * self.scale):
            raise ValueError(f"Quantile results for {', '.join(self.names)} exceed precision. Rebase or rescale.")
        point = QuantilePoint(q, pd.Series(params, index=self.names), relative,
                              loss*self.scale, None, None, None)
        if draw is None:
            point.model = self.model
            transform = transform * (self.scale / self.units)
            self._inference(point, residual, transform)
        return point

    def _inference(self, point, residual, transform):
        spread = min(np.std(residual, ddof=1), stats.iqr(residual, scale="normal"))
        bandwidth = .9 * spread * len(residual)**(-.2)
        point.reason = (f"Insufficient residual variation or local support for {self.outcome_name} "
                        f"at quantile {point.quantile:g} with {', '.join(self.names)}. "
                        "Check ties and exact fits, or use a better-supported quantile.")
        if min(point.quantile, 1-point.quantile) * len(residual) < 1:
            point.reason = (f"Quantile {point.quantile:g} of {self.outcome_name} leaves fewer than one "
                            "expected observation in a tail. Use a less extreme quantile or supply more rows.")
            return
        if bandwidth <= 128 * np.finfo(float).eps:
            return
        density = stats.norm.pdf(residual / bandwidth) / bandwidth
        jacobian = self.x.T @ (self.x * density[:, None])
        if np.linalg.matrix_rank(jacobian) != len(self.names):
            return
        try:
            basis = transform @ np.linalg.solve(jacobian, self.root)
        except np.linalg.LinAlgError:
            return
        variance = point.quantile * (1-point.quantile) * np.sum(basis**2, axis=1)
        if not np.all(np.isfinite(variance) & (variance > 0)):
            return
        point.basis = basis
        point.bandwidth = float(bandwidth * self.scale)
        point.reason = None

    def difference(self, low, high):
        return linear_parameters(high.relative - low.relative, self.offsets, 0)[0]

    def compare(self, low, high, draws):
        a, b = low.quantile, high.quantile
        delta = self.difference(low, high)
        reason = low.reason or high.reason
        if not reason:
            left, right = low.basis, high.basis
            shared = a * (1-b)
            cross = shared * np.sum(left * right, axis=1)
            variance = shared * np.sum((left-right)**2, axis=1)
            variance += (b-a) * np.sum(a * left**2 + (1-b) * right**2, axis=1)
            errors = np.sqrt(variance)
            if not np.all(np.isfinite(errors) & (errors > 0)):
                reason = f"Rescale {', '.join(self.names)} to represent the joint uncertainty."
        for index, name in enumerate(self.names):
            row = dict(term=name, lower_quantile=a, upper_quantile=b, difference=float(delta[index]),
                       std_error=None, p_value=None)
            details = {"upper_quantile": b, "covariance": None}
            if reason:
                details["inference_unavailable_reason"] = reason
            else:
                details["covariance"] = float(cross[index])
                row.update(std_error=float(errors[index]),
                           p_value=float(2 * stats.norm.sf(abs(delta[index] / errors[index]))))
                retain_tail(row, statistic=delta[index] / errors[index])
            if len(draws):
                samples = np.asarray(draws)[:, index]
                details["bootstrap_interval"] = np.percentile(samples, [2.5, 97.5]).tolist()
                if len(samples) > 1:
                    details["bootstrap_std_error"] = float(samples.std(ddof=1))
            yield row, details
