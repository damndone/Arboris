import numpy as np
import pandas as pd
import pytest


def test_n104_posthoc_retains_group_order_and_legacy_complex_refusal():
    from workbench.engine.packs.anova.estimation import _posthoc
    from workbench.statistical_tests import posthoc_anova

    frame = pd.DataFrame({"g": pd.Series([2, 10, None, 10, 2, 2, 10], dtype="Int64"),
                          "y": [1., 3., 999., 5., 1.5, np.nan, 3.5]})
    frame.index = np.zeros(len(frame), dtype=int)
    expected = posthoc_anova({"10": [3., 5., 3.5], "2": [1., 1.5]}, correction="bonferroni")
    result = _posthoc(frame, y="y", categorical=["g"], correction="bonferroni")
    assert result["comparisons"] == [{**row, "factor": "g"} for row in expected["comparisons"]]
    with pytest.raises(TypeError, match="complex"):
        _posthoc(frame.assign(y=frame.y.astype(complex)), y="y", categorical=["g"], correction="bonferroni")


def test_n104_tied_treatment_cuts_retain_only_supported_contrasts():
    from workbench.engine.goodman_bacon import goodman_bacon_decompose

    panel = pd.DataFrame({"id": np.repeat([1, 2, 3], 3), "t": np.tile([1, 4, 7], 3),
                          "cohort": np.repeat([2, 3, 0], 3), "y": [1., 3., 5., 2., 3., 5., 1., 1., 1.]})
    result = goodman_bacon_decompose(panel.sample(frac=1, random_state=3), y="y", time="t",
                                     entity="id", cohort="cohort")
    assert [row["estimate"] for row in result["components"]] == [3., 2.]
    assert result["forbidden_weight"] == 0


def test_n105_balanced_cells_use_typed_first_occurrences_and_preserve_declared_empty_level_errors():
    from workbench.engine.packs import repeated_measures_anova as pack

    request = pack.RepeatedMeasuresAnovaInput(
        operation_id=pack.MIXED_DESIGN_OPERATION_ID, response_column="y", subject_column="s",
        within_factor_columns=("w",), between_factor_column="g", correction="none",
    )
    frame = pd.DataFrame({"s": np.array([4, 3, 1, 2, 1, 2, 3, 4], dtype=np.int64) + 2**53,
                          "w": [-0., 2., 2., 0., 0., 2., 0., 2.],
                          "g": ["x", "y", "x", "y", "x", "y", "y", "x"],
                          "y": np.arange(8.)})
    design = pack._prepare_design(frame, request)
    assert tuple(value - 2**53 for value in design.subject_values) == (4, 3, 1, 2)
    assert np.signbit(design.within_values[0])
    assert design.subject_group_indices == (0, 1, 0, 1)
    np.testing.assert_array_equal(design.y, [[0., 7.], [6., 1.], [4., 2.], [3., 5.]])
    invalid = frame.assign(g=pd.Categorical(frame.g, categories=["y", "z", "x"]))
    with pytest.raises(pack.RepeatedMeasuresAnovaPackError, match="declares an empty level"):
        pack._prepare_design(invalid, request)
