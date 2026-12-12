import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, numeric_traits
from workbench.orchestrator import _reliability_checks
from workbench.variable_roles import infer_variable_roles


def test_numeric_traits_keep_role_evidence_and_exact_two_level_binary_rule(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({
        "treated": [np.nan, 1., -0., 1.],
        "always_zero": [-0., 0., np.nan, 0.],
        "other": [-2, 1, -2, 1],
        "id": np.arange(4, dtype=np.uint64) + 2**63,
        "duration": [0.25, 1., np.nan, 2.],
        "empty": np.nan,
        "nullable": pd.array([0, 1, None, 1], dtype="Int64"),
    })
    columns = list(frame.columns)
    assert numeric_traits(frame.treated).binary
    roles = infer_variable_roles(frame, columns)
    binary = _reliability_checks._detect_binary_vars(frame, columns)
    assert binary == {"treated", "nullable"}
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert roles == infer_variable_roles(frame, columns)
    assert binary == _reliability_checks._detect_binary_vars(frame, columns)


def test_infinite_values_retain_integer_conversion_order_and_native_failures_surface(monkeypatch):
    frame = pd.DataFrame({"x": [1., np.inf, 2.25]})
    with pytest.raises(OverflowError):
        infer_variable_roles(frame, ["x"])
    assert infer_variable_roles(frame.iloc[::-1].copy(), ["x"])["x"]["roles"]
    failed = type("FailedTraits", (), {"arboris_data_numeric_traits": lambda *_args: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: failed)
    with pytest.raises(RuntimeError, match="numeric traits"):
        infer_variable_roles(frame, ["x"])
