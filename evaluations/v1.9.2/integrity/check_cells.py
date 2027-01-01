"""Check each cohort-period contrast and both refusals on panels with a gap before or after treatment."""

from itertools import product
import json
import sys

from reference_tools import new_directory, references
from test_v192_cs_event_time import estimate
from test_v192_sa_identification import panel
from workbench.engine.cs_attgt import CS_BASE_PERIOD_VALUES, CS_CONTROL_GROUP_VALUES, CS_EST_METHOD_VALUES


def fits(folder):
    rows = {}
    initial = panel()
    grid = list(product((0, 1), CS_BASE_PERIOD_VALUES, CS_CONTROL_GROUP_VALUES, CS_EST_METHOD_VALUES))
    for case, gap in (("post", 1), ("pre", -3)):
        data = initial[initial.year - initial.cohort != gap].copy()
        data.fillna({"cohort": 0}).to_csv(folder / (case + ".csv"), index=False)
        for advance, base, control, method in grid:
            settings = dict(control_group=control, base_period=base, est_method=method, anticipation=advance)
            current = estimate(data, method_version=2, **settings)
            old = estimate(data, method_version=1, honest_did=False, **settings)
            for section in ("att_gt", "aggregations", "diagnostics"):
                assert json.dumps(current[section]) == json.dumps(old[section])
            reason = "HONEST_REFERENCE_PERIOD" if advance else "HONEST_EVENT_TIME_GAP"
            for name in ("rm", "sd"):
                track = current["honest_did"][name]
                assert track["status"] == "not_available" and reason in track["reason"]
                assert "post_average" not in track and "per_event_time" not in track
            key = f"{case}_{advance}_{int(base == 'universal')}_{int(control == 'not_yet')}"
            for cell in current["att_gt"]:
                label = f"{key}_{int(cell['g'])}_{int(cell['t'])}"
                row = [cell["n_treated"], cell["n_control"]]
                if cell["valid"]:
                    row.extend((cell["att"], cell["se"]))
                else:
                    assert cell["att"] is cell["se"] is None
                assert method not in rows.setdefault(label, {})
                rows[label][method] = row
    print("Same main results and both refusals across", 2 * len(grid), "configurations")
    return rows


def main(folder):
    rows = fits(folder)
    (folder / "actual.json").write_text(json.dumps(rows))
    for language, lines in references(folder, "cells"):
        table = {k: list(map(float, values)) for k, *values in map(str.split, lines)}
        assert len(table) == len(lines) and table.keys() == rows.keys()
        errors = [0., 0.]
        valid = count = 0
        for key, reference in table.items():
            assert set(rows[key]) == set(CS_EST_METHOD_VALUES)
            for method, actual in rows[key].items():
                assert actual[:2] == reference[:2] and len(actual) == len(reference), (key, method)
                count += 1
                if len(reference) == 2:
                    continue
                valid += 1
                for i, (a, b) in enumerate(zip(actual[2:], reference[2:], strict=True)):
                    difference = abs(a - b)
                    assert difference < 1e-12, (key, method, difference)
                    errors[i] = max(errors[i], difference)
        print(language, count, "cells,", valid, "identified, maximum effect and SE differences", errors)


if __name__ == "__main__":
    main(new_directory(sys.argv[1]))
