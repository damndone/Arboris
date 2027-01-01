"""Compare the fitted values, ordered probabilities and effects in a complete browser manifest."""
from argparse import ArgumentParser
import json
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np


def reference(source):
    lines = source.read_text().splitlines()
    assert lines.pop() == "complete"
    return {k: np.asarray(v, float) for k, *v in map(str.split, lines)}


def observations(folder):
    manifest = (folder / "manifest.jsonl").read_text().splitlines()
    for row in map(json.loads, manifest):
        case = row["case"]
        if row["status"] != "completed":
            continue
        project = row.get("project", "Synthetic-" + case)
        assert Path(project).name == project and project.startswith("Synthetic-")
        path = folder / project / urlsplit(row["url"]).path.lstrip("/")
        assert path.resolve().parent.parent == (folder / project).resolve()
        models = (json.loads(p.read_bytes()) for p in (path / "model_results").glob("*.json"))
        model, = (m for m in models if m.get("coefficients"))
        if case in {"probit", "logit", "log", "rate"}:
            yield case, model["fitted_values"]
        elif case == "reduced":
            yield case, [model["coefficients"][k]["estimate"] for k in ("Intercept", "z")]
        elif case in {"threshold", "ordered"}:
            for level in model["outcome_levels"]:
                yield model["link"] + "-" + level, [p["probabilities"][level] for p in model["predicted_probabilities"]]
        elif case in {"simple", "interaction", "switching"}:
            source = json.loads((path / (model["model_type"] + ".json")).read_bytes())
            assert model["nobs_basis"] == "units"
            yield case + "-size", [model["nobs"], model["n_rows"]]
            overall = model["coefficients"]["ATT"]["estimate"]
            if case == "switching":
                event = source["event_study"]
                effects = [v for k, v in zip(event["event_time"], event["estimate"], strict=True) if k >= 0]
                yield case, [*effects, overall]
            else:
                label = "dr" if case == "simple" else "saturated"
                cells = sorted(source["att_gt"], key=lambda cell: (cell["g"], cell["t"]))
                yield label + "-cells", [cell["att"] for cell in cells if cell["t"] >= cell["g"]]
                yield label, [overall]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("browser", type=Path)
    parser.add_argument("references", type=Path, nargs=2)
    args = parser.parse_args()
    actual = dict(observations(args.browser))
    for file in args.references:
        expected = reference(file)
        assert actual.keys() == expected.keys()
        for key, values in actual.items():
            assert len(values) == len(expected[key])
            print(file.parent.name, key, len(values), np.max(np.abs(expected[key] - values)), flush=True)
            np.testing.assert_allclose(values, expected[key], rtol=0, atol=1e-12, equal_nan=False)
    print("Verified", sum(map(len, actual.values())), "values against both references")


if __name__ == "__main__":
    main()
