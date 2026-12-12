import numpy as np
import pandas as pd
import pytest

from workbench.survey import SurveyDesign, SurveyEngineError


@pytest.mark.parametrize("strata", [None, "s"])
def test_unclustered_design_counts_observations_without_strings_or_boxed_fpc_values(strata, monkeypatch):
    frame = pd.DataFrame({"w": 1., "s": ["b", "a", "a", "b", "a"],
                          "n": np.full(5, 2**60 + 1, dtype=np.uint64)}, index=[3, 5, 3, 5, 1])
    reference = SurveyDesign(frame, "w", strata=strata)
    expected = reference._psu_key.groupby(reference._stratum_key).nunique()
    monkeypatch.setattr(SurveyDesign, "_psu_key", property(lambda _: pytest.fail("count rows directly")))
    original = pd.Series.tolist

    def check_numeric_inputs(series):
        assert series.name != "n", "borrow the numeric FPC column"
        return original(series)

    monkeypatch.setattr(pd.Series, "tolist", check_numeric_inputs)
    design = SurveyDesign(frame, "w", strata=strata, fpc="n")
    assert design.n_psu == 5 and design.degf == 5 - len(expected)
    pd.testing.assert_series_equal(design.psu_counts(), expected)
    assert design._fpc_fractions() == {key: count / float(2**60 + 1) for key, count in expected.items()}
    frame.iloc[0, 2] = 3
    with pytest.raises(SurveyEngineError, match="constant within each stratum"):
        design._fpc_fractions()
