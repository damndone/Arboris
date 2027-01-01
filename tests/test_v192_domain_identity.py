import operator

import numpy as np
import pandas as pd
import pytest

from consistency_cases import analysis
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.survey.domain import domain_mask


def survey():
    i = np.arange(120)
    x = i % 15 - 7
    eligible = (i // 15) % 2
    return pd.DataFrame(dict(idx=i, parcel=2**53 + eligible, eligible=eligible,
                             psu=i//30*3 + i%3, wt=1 + i//30%2, x=x,
                             y=2 + x*np.where(eligible == 1, 3, -3) + x**2*.05 + (i//30%3-1)))


@pytest.mark.parametrize("token", ["9007199254740993", "9007199254740993.0", "9.007199254740993e15",
                                   "+90071992547409930e-1"])
def test_domain_keeps_the_requested_people_and_design_not_just_the_count(tmp_path, token):
    data = survey()
    expression = f"parcel == {token}"
    keep = domain_mask(expression, data)
    assert data.idx[keep].tolist() == data.idx[data.eligible == 1].tolist()
    _, fit = analysis(tmp_path, data, mode="auto", sampling_weight="wt", survey_psu_col="psu",
                      survey_subpop=expression)
    assert fit["nobs"] == 120 and fit["nobs_subpopulation"] == 60
    assert fit["survey_design"]["subpopulation"] == expression
    assert fit["fit_policy_version"] == 7
    row = fit["coefficients"]["x"]
    np.testing.assert_allclose([row["estimate"], row["std_error"], row["p_value"]],
                               [3., .026017111181134301, 2.6105934789645077e-18], rtol=1e-12, atol=0)


@pytest.mark.parametrize("symbol,operation", [("==", operator.eq), ("!=", operator.ne), ("<=", operator.le),
                                            (">=", operator.ge), ("<", operator.lt), (">", operator.gt)])
@pytest.mark.parametrize("origin", [2**53, -(2**58), 2**63+3])
def test_typed_signed_and_unsigned_comparisons_include_every_operator(origin, symbol, operation):
    data = pd.DataFrame({"key": [origin+i for i in range(5)], "in_scope": [1, 1, 1, 1, 0]})
    boundary = origin+1
    request = f"not (key {symbol} {boundary}.0 or in_scope == 0)"
    expected = [not (operation(origin+i, boundary) or i == 4) for i in range(5)]
    np.testing.assert_array_equal(domain_mask(request, data), expected)


@pytest.mark.parametrize("expression,field", [("eligible != '0'", "eligible"), ("not eligible == '0'", "eligible"),
                                              ("text != 1", "text"), ("parcel == 9007199254740992.5", "parcel"),
                                              ("parcel != 1e-9999", "parcel"), ("flag != 'True'", "flag")])
def test_neither_inequality_nor_negation_can_turn_a_type_error_into_everyone(expression, field):
    data = survey().assign(text="abc", flag=True)
    with pytest.raises(ValueError, match=field):
        domain_mask(expression, data)


def test_original_replay_and_text_selection_are_preserved():
    data = survey()
    expr = "parcel == 9007199254740993.0"
    with applying_fit_policy({"fit_policy_version": 6}):
        assert domain_mask(expr, data).all()
        assert domain_mask("eligible != '0'", data).all()
    data["label"] = np.where(data.eligible == 1, "含点.0", "0")
    np.testing.assert_array_equal(domain_mask("label != '0'", data), data.eligible == 1)
    assert domain_mask("label == '含点.0'", data).sum() == 60
    assert domain_mask(expr, data).sum() == 60


@pytest.mark.parametrize("expr", ["eligible != 0", "not (eligible == 1)", "eligible < 1 or parcel > 0"])
def test_missing_domain_membership_cannot_become_a_positive_case_by_negation(expr):
    data = survey().astype({"eligible": "Int64"})
    data.loc[17, "eligible"] = None
    with pytest.raises(ValueError, match="(?i)eligible.*missing"):
        domain_mask(expr, data)


def test_numeric_column_cannot_substitute_a_float_for_a_wide_identifier():
    data = survey().astype({"parcel": "float64"})
    with pytest.raises(ValueError, match="parcel"):
        domain_mask("parcel == 9.007199254740993e15", data)


def test_compiled_domain_literals_must_preserve_integer_identity_or_decline_the_language():
    from workbench.script_export.exporters.survey import domain
    from workbench.script_export.plan import ScriptExportRefusal

    expression = "parcel == 9007199254740993.0"
    assert "9007199254740993" in domain(expression, "python", "df")
    for target in ("r", "stata"):
        with pytest.raises(ScriptExportRefusal, match="parcel"):
            domain(expression, target, "df")
