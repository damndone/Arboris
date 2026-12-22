"""The coefficient reader retains the stored p-value and its reporting precision."""
import pytest

from workbench.agent.context_tools_support.coefficients import _public_requested_model_coefficients


@pytest.mark.parametrize(("p", "engine", "display"), [
    (0.0, "linearmodels", "< 0.001"), (0.000001, "linearmodels", None),
    (None, "linearmodels", None), (False, "linearmodels", None), (0.0, "external", None),
])
def test_iv_v1_rounded_zero_display(p, engine, display):
    fit = {"schema_version": 1, "model_type": "iv_2sls", "model_id": "iv_2sls_1", "engine": engine,
           "coefficients": {"x": {"estimate": 1, "std_error": 0.1, "p_value": p}}}
    result = _public_requested_model_coefficients(run_id="fit", result=fit, requested_terms=("x",))
    row, = result["coefficients"]
    assert row.get("p_value_display") == display
    assert row["p_value"] == (None if p is False else p)
