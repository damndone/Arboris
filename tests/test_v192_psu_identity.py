import numpy as np
import pandas as pd
import pytest

from consistency_cases import design_fit, survey_data
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.survey.design import SurveyDesign
from workbench.survey.replicates import build_replicates


def labels(units=4, delimiter="||"):
    data = survey_data()
    group = np.arange(len(data)) // 20
    key = "East" + delimiter + "North"
    return data.assign(stratum=np.where(group < 4, "East", key),
                       psu=[("North"+delimiter if i < 4 else "") + "Town" + str(i % units) for i in group])


def design(data, **options):
    return SurveyDesign(data, weight="wt", strata="stratum", psu="psu", **options)


@pytest.mark.parametrize("delimiter", ["||", ":", "|", " / ", "\u241e", "__"])
def test_primary_sampling_units_are_pairs_not_joined_labels(tmp_path, delimiter):
    data = labels(delimiter=delimiter)
    _, fit = design_fit(tmp_path, data)
    info = fit["survey_design"]
    assert info["n_psu"] == len(data[["stratum", "psu"]].drop_duplicates()) == 8
    assert info["degf"] == info["inference_degf"] == 6
    row = fit["coefficients"]["x"]
    np.testing.assert_allclose([row[k] for k in ("estimate", "std_error", "p_value", "ci_lower", "ci_upper")],
                               [.58684210526315839, .20682115089609945, .02966657041112479,
                                .080768980068050777, 1.0929152304582659], atol=1e-12, rtol=0)


@pytest.mark.parametrize("method,units", [("jackknife", 4), ("bootstrap", 4), ("brr", 2)])
def test_replicates_never_share_a_unit_between_strata(method, units):
    frame = labels(units).sample(frac=1, random_state=478).assign(fpc=10)
    reference = frame.assign(stratum=frame.stratum.str.replace("||", "/", regex=False))
    collided = design(frame, fpc="fpc")
    clear = design(reference, fpc="fpc")
    assert collided.n_psu == clear.n_psu == 2*units
    assert sorted(collided._fpc_fractions().values()) == [units / 10] * 2
    weights, scales = build_replicates(collided, method)
    expected, factors = build_replicates(clear, method)
    np.testing.assert_array_equal(scales, factors)
    np.testing.assert_array_equal(weights, expected)


def test_nested_codes_remain_distinct_when_lexical_forms_overlap():
    data = labels()
    data["psu"] = pd.Series([1, "1", 2, "2"]*40, dtype=object)
    assert design(data).n_psu == 8


def test_old_unit_encoding_is_scoped_to_its_recorded_version():
    data = labels()
    with applying_fit_policy({"fit_policy_version": 6}):
        assert design(data).n_psu == 4
    assert design(data).n_psu == 8


def test_non_unique_stratum_display_labels_do_not_merge_strata():
    from workbench.survey.errors import SurveyEngineError

    data = labels().assign(stratum=pd.Series([1]*80 + ["1"]*80, dtype=object))
    with pytest.raises(SurveyEngineError, match="(?i)stratum.*(distinct|ambiguous)"):
        design(data).psu_counts()
