"""Construct the single synthetic data file. Nothing here is provided as an answer to the Agent."""
from datetime import datetime
from pathlib import Path
import numpy as np
import pandas as pd

folder = Path(__file__).resolve().parent
rng = np.random.default_rng(42638)
n = 384
tenure = rng.integers(1, 11, n)
spend = np.round(np.maximum(0, rng.normal(28 + 1.1 * tenure, 14, n)), 2)
p = 1 / (1 + np.exp(-(-1.8 + 0.036 * spend + 0.10 * tenure)))
renewed = rng.binomial(1, p)
df = pd.DataFrame({"renew_flag": renewed.astype("int8"), "spend_k": spend,
                   "tenure_years": tenure.astype("int16")})
target = folder / "renewal.dta"
if target.exists():
    raise FileExistsError(target)
df.to_stata(target, write_index=False, version=118, time_stamp=datetime(2026, 1, 1),
            variable_labels={"renew_flag": "合同是否续约", "spend_k": "年度服务投入（千元人民币）", "tenure_years": "合同年数（年）"},
            value_labels={"renew_flag": {0: "未续约", 1: "续约"}})
