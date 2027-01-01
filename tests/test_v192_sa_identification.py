"""Sun-Abraham reports an effect only when the panel identifies it.

A cohort without its reference year used to report effects relative to its last year, with the opposite sign, and a
year seen only by treated cohorts reported differences between cohorts. Neither raised a warning.
"""
from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from workbench.contracts.model.result_versions import method_facts
from workbench.econometrics.runner import run_sa_did
from workbench.engine.did_spec import normalize_did_input
from workbench.engine.sa_attgt import estimate_sa, estimate_sa_saturated, identified_cells
from workbench.engine.sa_spec import SASpecError
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results

FIXTURES = Path(__file__).parent / "fixtures" / "sa_identification"
FIXEST = json.loads((FIXTURES / "fixest.json").read_text())
UNSEEN = {
    "complete": lambda d: np.zeros(len(d), dtype=bool),
    "no_reference_year": lambda d: (d.cohort == 2006) & (d.year == 2005),
    "part_of_cohort_has_reference": lambda d: (d.cohort == 2006) & (d.year == 2005) & (d.unit % 8 != 2),
    "year_of_one_cohort": lambda d: (d.year == 2009) & (d.cohort != 2006),
    "year_of_two_cohorts": lambda d: (d.year == 2009) & ~d.cohort.isin([2004, 2006]),
    "late_years_of_treated": lambda d: (d.year >= 2008) & d.cohort.isna(),
    "separate_controls": lambda d: (d.cohort.isna() & (d.year >= 2005)) | ((d.cohort == 2003) & (d.year < 2005)),
}


def panel(name="complete"):
    data = pd.read_csv(FIXTURES / "panel.csv", dtype={"cohort": float})
    return data[~UNSEEN[name](data)].reset_index(drop=True)


def norm(data):
    return normalize_did_input(data, mode="cohort", entity="unit", time="year", y="y", cohort="cohort")


@pytest.mark.parametrize("name", UNSEEN)
def test_the_reported_effects_are_the_ones_fixest_gives_in_any_column_order(name):
    theirs = FIXEST[name]
    cells = {(g, t): (b, s) for g, t, ok, b, s in zip(*(theirs[k] for k in ("g", "t", "identified", "estimate", "se"))) if ok}
    result = run_sa_did(norm(panel(name)), cluster_var=None, method_version=2, B=50)
    ours = {(c["g"], c["t"]): (c["att"], c["se"]) for c in result["att_gt"]}
    assert ours.keys() == cells.keys()
    np.testing.assert_allclose([ours[k] for k in cells], list(cells.values()), rtol=0, atol=1e-9)
    omitted = {(c["g"], c["t"]) for c in result["diagnostics"]["omitted_cells"]}
    assert omitted == {(g, t) for g, t, ok in zip(theirs["g"], theirs["t"], theirs["identified"]) if not ok}
    named = " ".join(result["warnings"])
    assert all(f"cohort {g:g}" in named for g, _ in omitted)


def rational_free_effects(units, periods, cells, n_cells):
    """Cells that move in some direction leaving the fit unchanged, by exact elimination on the whole design.

    Also how many cell columns the unit effects, period effects and other cells already span.
    """
    n_units, n_periods = max(units) + 1, max(periods) + 1
    rows = []
    for u, p, c in zip(units, periods, cells):
        row = [Fraction(0)] * (n_units + n_periods + n_cells)
        row[u] = row[n_units + p] = Fraction(1)
        if c >= 0:
            row[n_units + n_periods + c] = Fraction(1)
        rows.append(row)
    pivots, at = [], 0
    for column in range(len(rows[0])):
        lead = next((i for i in range(at, len(rows)) if rows[i][column]), None)
        if lead is None:
            continue
        rows[at], rows[lead] = rows[lead], rows[at]
        scale = rows[at][column]
        rows[at] = [value / scale for value in rows[at]]
        for i, row in enumerate(rows):
            if i != at and row[column]:
                factor = row[column]
                rows[i] = [a - factor * b for a, b in zip(row, rows[at])]
        pivots.append(column)
        at += 1
    free = [c for c in range(len(rows[0])) if c not in pivots]
    first = n_units + n_periods
    moving = {c - first for c in free if c >= first}
    moving |= {column - first for column, row in zip(pivots, rows) if column >= first and any(row[c] for c in free)}
    return moving, n_cells - sum(column >= first for column in pivots)


def random_rows(rng):
    """Units by periods with random gaps; every third panel falls into two blocks that share no unit or period."""
    n_units, n_periods, share = int(rng.integers(4, 9)), int(rng.integers(3, 8)), rng.choice([.5, .8, 1.])
    split = rng.random() < 1 / 3
    return n_periods, [(u, p) for u in range(n_units) for p in range(n_periods)
                       if rng.random() < share and not (split and (u < n_units // 2) != (p < n_periods // 2))]


def _blocks(units, periods):
    joined = {("u", u): ("u", u) for u in units} | {("p", p): ("p", p) for p in periods}

    def root(node):
        while joined[node] != node:
            node = joined[node]
        return node

    for u, p in zip(units, periods):
        joined[root(("u", u))] = root(("p", p))
    return len({root(node) for node in joined})


def test_the_rule_agrees_with_exact_arithmetic_on_random_panels():
    rng, seen, separate = np.random.default_rng(192), 0, 0
    for _ in range(250):
        n_periods, grid = random_rows(rng)
        start = rng.choice([*range(1, n_periods), 99], 9)
        if len(grid) < 4:
            continue
        units, periods = (np.unique(part, return_inverse=True)[1] for part in np.array(grid).T)
        names = [(int(start[u]), p) if start[u] != 99 and p != start[u] - 1 else None for u, p in grid]
        keys = sorted({name for name in names if name})
        cells = np.array([keys.index(name) if name else -1 for name in names])
        identified, free = identified_cells(units, periods, cells, units.max() + 1, periods.max() + 1, len(keys))
        moving, redundant = rational_free_effects(units.tolist(), periods.tolist(), cells.tolist(), len(keys))
        assert set(np.flatnonzero(~identified)) == moving
        assert free == redundant
        seen += bool(moving) and len(moving) < len(keys)
        separate += _blocks(units, periods) > 1
    assert seen > 50 and separate > 30


def test_random_panels_are_never_called_uncertain():
    rng, fitted, separate = np.random.default_rng(193), 0, 0
    for _ in range(600):
        n_periods, grid = random_rows(rng)
        start = rng.choice([*range(1, n_periods), np.nan], 9)
        rows = [(u, p, start[u], rng.normal()) for u, p in grid]
        data = pd.DataFrame(rows, columns=["unit", "year", "cohort", "y"])
        try:
            estimate_sa_saturated(data, entity="unit", time="year", y="y", cohort="cohort", method_version=2)
        except SASpecError as error:
            assert "SA_RANK_UNCERTAIN" not in str(error)
            continue
        fitted += 1
        separate += _blocks(data.unit, data.year) > 1
    assert fitted > 100 and separate > 30


def test_separate_blocks_of_units_and_periods_give_the_effects_of_each_block():
    rows = [(0, 1, 2, 0), (0, 2, 2, 3), (1, 1, None, 1), (1, 2, None, 1.5), (2, 3, 4, 0), (2, 4, 4, 5), (3, 3, None, 2), (3, 4, None, 2.25)]
    data = pd.DataFrame(rows, columns=["unit", "year", "cohort", "y"]).astype(float)
    result = estimate_sa_saturated(data, entity="unit", time="year", y="y", cohort="cohort", method_version=2)
    assert result["omitted_cells"] == [] and (result["g"], result["e"]) == ([2., 4.], [0., 0.])
    np.testing.assert_allclose(result["beta"], [2.5, 4.75], rtol=0, atol=1e-12)


@pytest.mark.parametrize("name", ["no_reference_year", "year_of_two_cohorts", "late_years_of_treated"])
def test_reported_effects_do_not_depend_on_what_the_free_effects_are_set_to(name):
    data = panel(name)
    before = estimate_sa_saturated(data, entity="unit", time="year", y="y", cohort="cohort", method_version=2)
    left_out = {(c["g"], c["t"]) for c in before["omitted_cells"]}
    moved = data.assign(y=data.y + [40. if (g, t) in left_out else 0. for g, t in zip(data.cohort, data.year)])
    after = estimate_sa_saturated(moved, entity="unit", time="year", y="y", cohort="cohort", method_version=2)
    assert (after["g"], after["e"]) == (before["g"], before["e"])
    np.testing.assert_allclose(after["beta"], before["beta"], rtol=0, atol=1e-9)


def test_one_warning_covers_each_cohort_and_cause():
    def warnings(name):
        result = run_sa_did(norm(panel(name)), cluster_var=None, method_version=2, B=20)
        return [w for w in result["warnings"] if "identified" in w]

    assert warnings("complete") == []
    assert warnings("no_reference_year") == [
        "No effect of cohort 2006 is identified: it is not observed in its reference period 2005."]
    assert warnings("late_years_of_treated") == [
        f"The effect of cohort {g} in period 2008, 2009 is not identified: no untreated observations link them."
        for g in (2003, 2004, 2006)]


def test_a_panel_that_identifies_nothing_is_refused():
    data = panel()
    with pytest.raises(SASpecError, match="SA_NO_IDENTIFIED_CELLS.*cohort 2003.*not observed in its reference period 2002"):
        estimate_sa(norm(data[data.year != data.cohort - 1]), method_version=2)


def test_method_version_1_still_reports_what_it_did():
    bundle = estimate_sa(norm(panel("no_reference_year")), method_version=1)
    assert "omitted_cells" not in bundle.diagnostics and bundle.diagnostics["collinear_cells"]


def test_honest_did_does_not_run_across_a_missing_event_time():
    data = panel()
    single = data[data.cohort.isna() | (data.cohort == 2006)]
    gap = single[~((single.year == 2007) & single.cohort.isna())]
    result = run_sa_did(norm(gap), cluster_var=None, method_version=2, honest_did=True, B=20)
    assert 1. not in result["aggregations"]["dynamic"]["event_time"]
    for track in ("rm", "sd"):
        assert result["honest_did"][track] == {"status": "not_available",
                                               "reason": "HONEST_EVENT_TIME_GAP: no identified effect at event time 1."}


def test_one_untreated_observation_is_enough_to_identify_a_period():
    data = panel()
    only = data[(data.year < 2009) | data.cohort.notna() | (data.unit == 3)]
    bundle = estimate_sa(norm(only), method_version=2)
    assert bundle.diagnostics["omitted_cells"] == [] and len(bundle.estimates) == 27


def test_a_design_that_double_precision_cannot_separate_is_refused(monkeypatch):
    monkeypatch.setattr("workbench.engine.sa_attgt._COLLIN_TOL", 0.9)
    with pytest.raises(SASpecError, match="SA_RANK_UNCERTAIN"):
        estimate_sa(norm(panel()), method_version=2)


def test_a_saved_version_1_result_says_its_effects_can_be_wrong():
    saved = {"model_type": "sa_did", "model_id": "sa_did_1"}
    assert "wrong size or sign. Rerun with version 2" in method_facts(saved)["method_notice"]
    assert "method_notice" not in method_facts({**saved, "method_version": 2})


@pytest.mark.parametrize("controls", [[], ["baseline"]])
def test_the_result_says_beside_the_overall_effect_what_was_left_out(tmp_path, controls):
    root = create_project(tmp_path, "study").root
    source = tmp_path / "visits.csv"
    data = panel("no_reference_year")
    data.assign(baseline=data.unit % 5).to_csv(source, index=False)
    run = run_workflow(root, [source], mode="auto", model_type="sa_did", y="y", x=controls, entity_col="unit",
                       time_col="year", did_mode="cohort", did_cohort_col="cohort")["run_id"]
    shown, = read_model_results(root / "runs" / run)
    assert shown["method_notice"] == ("Controls not used by this estimator: baseline. " if controls else "") + (
        "No effect of cohort 2006 is identified: it is not observed in its reference period 2005. "
        "The ATT averages only the identified effects.")
    assert "No effect of cohort 2006 is identified" in (root / "runs" / run / "reports/report.html").read_text()
