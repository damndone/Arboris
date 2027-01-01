"""Read rendered segments at figure publication and match them to the synthetic result files."""
from pathlib import Path
from hashlib import sha256
import csv
import json
import os
import sys

import numpy as np

from samples import samples
from test_v192_results_intervals import run_case
from workbench import visualization as plots
from workbench.figure_plans import FIGURE_PLAN, ensure_figures


def capture(root):
    observed = {}

    def collect(frame, event, arg):
        if event == "call" and frame.f_code is plots._save.__code__:
            state = frame.f_locals
            key = state["artifact_id"]
            if key in ("coef_plot", "event_study"):
                axis = state["fig"].axes[0]
                observed[key] = {artist.get_label(): np.asarray(artist.get_segments())
                                 for artist in axis.collections if hasattr(artist, "get_segments")}

    previous = sys.getprofile()
    try:
        sys.setprofile(collect)
        ensure_figures(root)
    finally:
        sys.setprofile(previous)
    return observed


def main():
    os.umask(0o077)
    target = Path(sys.argv[1])
    target.resolve().relative_to((Path.cwd() / "local").resolve())
    target.mkdir()
    cases = dict(samples())
    rows = []
    for name in ("cluster", "did", "simple", "interaction", "switching"):
        root, packet = run_case(target, cases, name)
        event = json.loads((root / FIGURE_PLAN).read_bytes())["options"]["did_event_study"]
        plots_by_name = capture(root)
        for figure, artists in plots_by_name.items():
            path = root / "figures" / (figure + ".png")
            print(name, root, figure, sha256(path.read_bytes()).hexdigest(), flush=True)
            if figure == "coef_plot":
                terms = [v for term, v in packet["coefficients"].items() if term != "Intercept"]
                limits = [[v["ci_lower"], v["ci_upper"]] for v in terms if "ci_lower" in v and "ci_upper" in v]
                if limits:
                    np.testing.assert_array_equal(next(iter(artists.values()))[:, :, 0], limits)
                else:
                    assert not artists
            else:
                assert len(artists) == (2 if "uniform_band" in event else 1)
                for label, segments in artists.items():
                    expected = event.get("pointwise_ci") if "pointwise" in label else event["uniform_band"]
                    if expected is None:
                        expected = np.column_stack((event["ci_lower"], event["ci_upper"]))
                    np.testing.assert_array_equal(segments[:, :, 1], expected)
                    np.testing.assert_array_equal(segments[:, 0, 0], event["event_time"])
        if event is None:
            x = packet["coefficients"]["x"]
            rows.append([name, 0, x["estimate"], x["std_error"], packet["inference_config"]["effective_df"],
                         packet["inference_config"]["confidence_level"], "", x["ci_lower"], x["ci_upper"], "", ""])
        else:
            for i, time in enumerate(event["event_time"]):
                point = (event["pointwise_ci"][i] if "pointwise_ci" in event else
                         [event["ci_lower"][i], event["ci_upper"][i]])
                band = event["uniform_band"][i] if "uniform_band" in event else ["", ""]
                rows.append([name, time, event.get("estimate", event.get("coef"))[i], event["se"][i],
                             event.get("effective_df", ""), event["confidence_level"], event.get("uniform_crit", ""),
                             *point, *band])
        assert "coef_plot" in plots_by_name and ("event_study" in plots_by_name) == bool(event)
    with (target / "limits.csv").open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["case", "period", "estimate", "se", "df", "coverage", "critical", "low", "high", "bandlo", "bandhi"])
        writer.writerows(rows)
    print(len(rows), "interval rows verified")


if __name__ == "__main__":
    main()
