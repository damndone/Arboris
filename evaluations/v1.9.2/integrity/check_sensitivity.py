"""Check support, cell effects and entity standard errors against two independent programs."""

import json
import sys

import numpy as np

from reference_tools import new_directory, references
from test_v192_cs_event_time import cohort, estimate


def main(folder):
    actual = {}
    bounds = {}
    for case, gaps in (("complete", ()), ("post", (1,)), ("pre", (-3,)), ("start", (0,)), ("multiple", (1, 2))):
        data = cohort(*gaps)
        if not gaps:
            data = data.query("year >= 2003 and year <= 2007")
        data.fillna({"cohort": 0}).to_csv(folder / (case + ".csv"), index=False)
        result = estimate(data, method_version=2)
        dynamic = result["aggregations"]["dynamic"]
        for t, att, se in zip(dynamic["event_time"], dynamic["estimate"], dynamic["se"], strict=True):
            actual[f"{case}_{int(t)}"] = [att, se]
            if not gaps:
                actual[f"package_{int(t)}"] = [att, se]
        tracks = result["honest_did"]
        assert len({item["status"] for item in tracks.values()}) == 1
        actual[case + "_continuous"] = [int(tracks["rm"]["status"] == "ok")]
        if gaps:
            assert all("HONEST_EVENT_TIME_GAP" in item["reason"] for item in tracks.values())
        else:
            actual["package_average"] = [dynamic["overall"], dynamic["overall_se"]]
            for key, track in tracks.items():
                bounds[key] = [row[end] for end in ("lb", "ub") for row in track["post_average"]["results"]]
    (folder / "actual.json").write_text(json.dumps({**actual, **bounds}, indent=2))
    for language, lines in references(folder, "sensitivity"):
        theirs = {key: np.array(values, float) for key, *values in map(str.split, lines)}
        assert len(theirs) == len(lines)
        for key in ("rm", "sd"):
            diff = theirs.pop(key) - bounds[key]
            lower, upper = np.split(np.abs(diff), 2)
            half = np.abs(np.diff(diff.reshape(2, -1), axis=0)) / 2
            print(language, key, "maximum endpoint and half-width differences",
                  np.abs(diff).max(), half.max(), flush=True)
            if key == "rm":
                assert np.all(np.abs(diff) < 1e-12)
            else:
                assert lower[0] < 5e-6 and upper[0] < 5e-6
                assert np.all(lower[1:] < 1e-6) and np.all(upper[1:] < 1e-6)
                assert np.all(half < 1e-6)
        assert set(theirs) == set(actual), set(theirs) ^ set(actual)
        for key, values in actual.items():
            np.testing.assert_allclose(theirs[key], values, rtol=0, atol=1e-12, err_msg=key)
        print(language, len(theirs), "rows,", sum(map(len, actual.values())), "values, maximum difference",
              max(abs(theirs[key] - values).max() for key, values in actual.items()), flush=True)


if __name__ == "__main__":
    main(new_directory(sys.argv[1]))
