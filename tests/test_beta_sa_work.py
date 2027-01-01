"""Prove connectivity from reference support when possible, without weakening identification."""
from unittest.mock import patch

import numpy as np
import pytest

from test_study_sa_oracle import panel
from test_study_sa_v2 import norm
from test_v192_sa_identification import rational_free_effects
from workbench.engine import sa_attgt as sa


@pytest.mark.parametrize("permutation", (None, 37))
def test_each_unit_has_a_reference_in_connected_periods(permutation):
    units = np.array([0, 0, 0, 1, 1, 2, 2])
    periods = np.array([0, 1, 2, 1, 2, 0, 2])
    cells = np.array([-1, -1, -1, -1, 0, -1, 1])
    take = slice(None) if permutation is None else np.random.default_rng(permutation).permutation(len(units))
    with patch.object(sa, "connected_components", wraps=sa.connected_components) as graphs:
        mask, free = sa.identified_cells(units[take], periods[take], cells[take], 3, 3, 2)
    assert mask.tolist() == [True, True] and not free
    assert not graphs.called, "Use the complete reference unit and each other unit's observed reference to prove connectivity."


@pytest.mark.parametrize(("units", "periods", "cells"), [
    ([0, 0, 1, 1, 2, 2], [0, 1, 1, 2, 0, 2], [-1, -1, -1, 0, -1, 1]),
    ([0, 0, 0, 1, 1], [0, 1, 2, 1, 2], [-1, -1, -1, 0, 1]),
    ([0, 0, 0, 1, 1], [0, 1, 1, 1, 2], [-1, -1, -1, -1, 0]),
    ([0, 1, 2, 2], [0, 0, 1, 2], [-1, 0, -1, 1]),
    ([0, 0, 1, 1, 2, 2], [0, 1, 1, 2, 0, 2], [-1, -1, -1, -1, -1, 0]),
])
def test_holes_duplicates_and_separate_blocks_use_exact_support(units, periods, cells):
    count = max(cells) + 1
    moving, free = rational_free_effects(units, periods, cells, count)
    actual, redundant = sa.identified_cells(np.array(units), np.array(periods), np.array(cells),
                                           max(units)+1, max(periods)+1, count)
    assert set(np.flatnonzero(~actual)) == moving
    assert redundant == free


@pytest.mark.parametrize("case", ["balanced", "unbalanced", "collinear", "mixed"])
def test_sample_balance_after_exclusions(case):
    data = norm(panel(case).sample(frac=1, random_state=8))
    result = sa.estimate_sa(data, method_version=2)
    kept = data.frame[~(data.frame._did_cohort <= data.frame.year.min())]
    assert result.diagnostics["balanced"] == (kept.groupby("id").year.nunique() == kept.year.nunique()).all()
    assert result.diagnostics["design_rows"] == len(kept)
