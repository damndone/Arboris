import numpy as np
import pandas as pd
import pytest

from workbench import native_io
from workbench.canonical import CanonicalJSONError
from workbench.engine.packs.arma_garch.input import dataframe_canonical_hash


def cases():
    n = 1000000000000000128
    yield pd.DataFrame({"n": [n], "f": [float(n)]})
    yield pd.DataFrame({"f": [float(n)], "n": [n]})
    yield pd.DataFrame({"n": [n, -2**63], "b": [True, False]})
    yield pd.DataFrame({"空": [None, np.nan, np.inf, -np.inf], "k": [pd.NA, "e\u0301", "\\\n\"", None]},
                       index=pd.Index([1, "x", None, 1], dtype=object))
    yield pd.DataFrame(index=range(1, 4))
    yield pd.DataFrame(columns=["a", "a"])
    yield pd.DataFrame({"t": pd.to_datetime([1, None, 2], utc=True), "k": [("a",), ("a", "b"), ()],
                        "f": [-0., 3.2, 1e-10], "b": [True, True, False]})
    yield pd.DataFrame({"x": np.arange(4097, dtype=np.int32), "f": np.full(4097, -0.0)},
                       index=pd.RangeIndex(4097, 0, -1))


def test_n110_frame_digests_match_legacy_even_when_mixed_numeric_keys_compare_equal(monkeypatch):
    expected = [
        "ecde45da08f440d507a12635e8d608c135d71e8245e9cbc11f14706dc0211634",
        "d05104ca199f97ae6e37110049eff77328b179d679cc4f15b91730d750b6e010",
        "b44e7b78106bd432eb70c4829dedbec999809fc40df775ab17eaf0f57a7640f6",
        "d6887939bddcb248347997db2f46f264ceba188e03605eb0f6960366cf1e74e3",
        "1ba11adfb38a8de4ca99ab9647f07eb2856fcb58f6a3c5584c996939937987af",
        "9f3147038d838928ed9e25db83a9b86d940efb35acd1ed4c262d46947ecea119",
        "5549e9d73ca49b3d6792f6ee2855ea789cc9218f02eb307fb8fc432040c5b148",
        "1d2e5b53d6e4bbbc92fa3dec04f8eb21ac54b76dea4d3b90a88cbe1bc7f71b54",
    ]
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(native_io, "module", lambda: None)
        assert [dataframe_canonical_hash(frame) for frame in cases()] == expected
        with pytest.raises(CanonicalJSONError, match="surrogate"):
            dataframe_canonical_hash(pd.DataFrame({"t": ["\ud800"]}, dtype=object))
