import numpy as np
import pandas as pd
import pytest

from consistency_cases import analysis


def risk_rows(n):
    i = np.arange(n)
    return pd.DataFrame(dict(time=i + 1, event=1, exposure=(i < n//2).astype(int)))


def cox(folder, data, terms=("exposure",), **options):
    try:
        return analysis(folder, data, "survival_cox", y="time", x=terms,
                        model_options=dict(event_column="event", **options))[1]
    except AssertionError as exc:
        assert not list(folder.rglob("survival_cox_1.json"))
        raise ValueError(str(exc)) from exc


@pytest.mark.parametrize("ties", ["breslow", "efron"])
@pytest.mark.parametrize("n", [48, 96, 160])
@pytest.mark.parametrize("direction", [-1, 1])
def test_no_finite_risk_ratio_when_every_informative_death_points_the_same_way(tmp_path, ties, n, direction):
    data = risk_rows(n)
    data.exposure *= direction
    with pytest.raises(ValueError, match="(?i)(monotone|separat).*exposure"):
        cox(tmp_path, data.sample(frac=1, random_state=n), ties=ties)
    assert not (tmp_path / "survival/evidence.json").exists()


def test_separation_can_depend_on_a_combination_even_with_tied_events_and_censoring(tmp_path):
    data = risk_rows(48)
    noise = np.random.default_rng(300).normal(size=len(data))
    data = data.assign(time=(data.time+1)//2, event=(data.time % 7 != 0).astype(int),
                       first=noise, second=noise - data.exposure)
    with pytest.raises(ValueError, match="(?i)(monotone|separat)") as caught:
        cox(tmp_path, data, ("first", "second"), ties="efron")
    assert all(k in str(caught.value) for k in ["first", "second"])


def test_delayed_entry_removes_an_apparent_counterexample(tmp_path):
    data = risk_rows(48)
    data.loc[0, "exposure"] = 0
    data["arrival"] = np.where(data.exposure == 1, 1, 0)
    with pytest.raises(ValueError, match="(?i)(monotone|separat).*exposure"):
        cox(tmp_path, data, entry_column="arrival")


def test_overlapping_risk_sets_support_a_finite_hazard_ratio(tmp_path):
    data = risk_rows(48)
    data.loc[[1, 46], "exposure"] = [0, 1]
    row = cox(tmp_path, data, ties="efron")["coefficients"]["exposure"]
    np.testing.assert_allclose([row["estimate"], row["std_error"]], [1.5158600306244248, .32998333236233063],
                               rtol=0, atol=1e-12)


def test_no_variation_within_a_risk_set_is_not_population_variation(tmp_path):
    data = risk_rows(48)
    data["arrival"] = np.where(data.exposure == 1, 0, 24)
    with pytest.raises(ValueError, match="(?i)(risk set|identif).*exposure"):
        cox(tmp_path, data, entry_column="arrival")


@pytest.mark.parametrize("delay", [True, False])
def test_compressed_risk_constraints_agree_with_every_actual_pair(delay):
    from scipy.optimize import linprog
    from workbench.checks.fit_checks import NoFiniteEstimates, require_risk_overlap

    random = np.random.default_rng(214)
    seen = set()
    for _ in range(60):
        times = random.integers(1, 16, 16)
        status = random.integers(0, 2, len(times))
        starts = random.integers(0, times) if delay else np.zeros_like(times)
        values = random.integers(-1, 2, (len(times), 3))
        pairs = np.vstack([values[i] - values[(starts < times[i]) & (times >= times[i])]
                           for i in np.flatnonzero(status)])
        result = linprog(-pairs.sum(axis=0), A_ub=-pairs, b_ub=np.zeros(len(pairs)), bounds=(-1, 1))
        assert result.success
        finite = result.fun >= -1e-9 and np.linalg.matrix_rank(pairs) == values.shape[1]
        try:
            require_risk_overlap(values, ["a", "b", "c"], times, status, starts if delay else None)
        except NoFiniteEstimates:
            assert not finite
        else:
            assert finite
        seen.add(bool(finite))
    assert seen == {False, True}


def test_a_late_counterexample_outside_the_initial_constraints_changes_the_verdict():
    from workbench.checks.fit_checks import NoFiniteEstimates, require_risk_overlap

    data = risk_rows(5071)
    x = data[["exposure"]].to_numpy(dtype=float)*1e-13

    def check():
        require_risk_overlap(x, ["exposure"], data.time.to_numpy(), data.event.to_numpy(), None)

    with pytest.raises(NoFiniteEstimates, match="exposure"):
        check()
    x[-2] = 1e-13
    check()


def test_tied_deaths_have_equal_priority_regardless_of_input_order():
    from workbench.checks.fit_checks import require_risk_overlap

    data = risk_rows(24)
    data.time = 7
    for values in (data, data.iloc[::-1]):
        require_risk_overlap(values[["exposure"]], ["exposure"], values.time.to_numpy(),
                             values.event.to_numpy(), None)
