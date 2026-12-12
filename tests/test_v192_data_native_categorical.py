import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps


def test_n34_recipe_integer_keys_avoid_cardinality_scan_and_keep_label_bytes(monkeypatch):
    from tests.test_feature_recipe_v186 import _recipe
    from workbench.predictive_research import feature_recipe

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")

    def recodes():
        for values, mapping in (
            ([2**60, 2**60 + 1, 2**60 + 2], {str(2**60): 1, str(2**60 + 1): 2}),
            ([1, 2, 1], {1: 7, 2: 8}),
            ([0., -0., np.nan], {"0": -0., "2": 3.}),
            ([1., np.inf, 9.5], {"1": 4}),
        ):
            recipe = _recipe("recode", inputs=("x",), output="group",
                             parameters={"input": "x", "mapping": mapping, "default": 9})
            frame = pd.DataFrame({"x": values}, index=[4, 1, 4])
            yield feature_recipe.apply_feature_recipe(frame, recipe)["group"]

    with monkeypatch.context() as patch:
        patch.setattr(feature_recipe, "_string_key_lookup", lambda *_: pytest.fail("Avoid scanning all unique source values"))
        native = list(recodes())
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    for got, expected in zip(native, recodes(), strict=True):
        pd.testing.assert_series_equal(got, expected, check_exact=True)
        assert got.to_numpy().tobytes() == expected.to_numpy().tobytes()
