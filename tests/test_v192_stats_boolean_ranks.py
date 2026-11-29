"""R references use the numeric 0/1 encoding of Workbench boolean indicators."""

import pandas as pd
import pytest

from workbench.statistical_tests import run_named_statistical_test, run_statistical_tests


@pytest.mark.parametrize("named", [True, False])
def test_boolean_indicator_rank_correlations_match_r(named):
    indicator = [True, False, True, False, False, True]
    scores = [1, 3, 2, 5, 4, 6]
    if named:
        # derive_boolean produces this nullable pandas dtype.
        frame = pd.DataFrame({"flag": pd.array([*indicator, pd.NA], dtype="boolean"),
                              "score": [*scores, 7]})
        result = run_named_statistical_test(frame, family="rank_correlations",
                                            analysis_columns=list(frame), numerical_engine_version="v2")
    else:
        frame = pd.DataFrame({"flag": indicator, "score": scores})
        result = run_statistical_tests(frame, analysis_columns=list(frame),
                                       rank_correlation_engine_version="v2")["rank_correlations"]
    # cor.test(as.integer(flag), score, method=m, exact=FALSE) for each complete pair.
    expected = [(-0.29277002188455997, 0.57339225382535519),
                (-0.25819888974716115, 0.51269076026192328)]
    for row, reference in zip(result["results"], expected, strict=True):
        assert row["nobs"] == 6
        assert row["computation"]["engine"] == "rust-stats-core"
        assert (row["statistic"], row["p_value"]) == pytest.approx(reference, rel=1e-10, abs=0)


def test_boolean_response_mann_whitney_matches_r():
    frame = pd.DataFrame({"flag": [True, False, True, False, False, True],
                          "group": ["a"] * 3 + ["b"] * 3})
    result = run_named_statistical_test(frame, family="nonparametric",
                                        analysis_columns=list(frame), numerical_engine_version="v2")
    row, = result["results"]
    # wilcox.test(c(1,0,1), c(0,0,1), exact=FALSE, correct=TRUE)
    assert row["nobs"] == 6
    assert row["test_type"] == "mann_whitney_u"
    assert (row["statistic"], row["p_value"]) == pytest.approx((6., 0.6192567541768621), rel=1e-10, abs=0)
