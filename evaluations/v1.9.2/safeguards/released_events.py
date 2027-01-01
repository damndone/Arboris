"""Replay the release-tag sensitivity code on two short dynamic inputs from a balanced treatment design."""

from collections import defaultdict
import hashlib
import inspect
import json
import subprocess
import sys
from types import ModuleType

from references import directory
from test_v192_event_span import cohort, norm, with_half_period
from workbench.engine.cs_aggregate import aggregate
from workbench.engine.honest_did_adapter import event_time_problem
from workbench.engine.sa_attgt import estimate_sa


def groups():
    tags = subprocess.check_output(["git", "tag", "-l", "v1.*", "--sort=v:refname"], text=True).splitlines()
    by_code = defaultdict(list)
    for tag in tags[tags.index("v1.5.7"):tags.index("v1.9.2.1")+1]:
        def read(path):
            return subprocess.check_output(["git", "show", f"{tag}:backend/workbench/{path}.py"])
        runner = read("econometrics/runner")
        assert b"honest_did_from_cs_dynamic(" in runner and b"require_consecutive" not in runner
        assert b"def run_cs_did(" in runner
        sa = b"def run_sa_did(" in runner
        code = read("engine/honest_did")
        support = read("engine/highs_lp") if b"from .highs_lp" in code else b""
        by_code[support, code, read("engine/honest_did_adapter")].append((tag, sa))
    return by_code


def historical(sources):
    name = "workbench.historical_" + hashlib.sha256(b"".join(sources)).hexdigest()
    package = sys.modules[name] = ModuleType(name)
    package.__path__ = []
    for part, contents in zip(("highs_lp", "honest_did", "honest_did_adapter"), sources, strict=True):
        if contents:
            module = sys.modules[name+"."+part] = ModuleType(name+"."+part)
            module.__package__ = name
            module.__file__ = name+"/"+part+".py"
            exec(compile(contents, module.__file__, "exec"), module.__dict__)
    return module.honest_did_from_cs_dynamic


def check(folder):
    cases = {}
    for key, data in (("gap", cohort(1).query("2003 <= year <= 2008")), ("uneven", with_half_period())):
        bundle = estimate_sa(norm(data), method_version=2)
        dynamic = aggregate(bundle, "dynamic")
        assert event_time_problem(dynamic["label"])
        print(key, len(data), list(map(float, dynamic["label"])), flush=True)
        cases[key] = dynamic, bundle
    for sources, tags in groups().items():
        digest = hashlib.sha256(b"".join(sources)).hexdigest()
        call = historical(sources)
        settings = {"workers": 1} if "workers" in inspect.signature(call).parameters else {}
        results = {}
        for key, (dynamic, bundle) in cases.items():
            raw = call(dynamic, row_cluster=bundle.aux["row_cluster"], n_total=len(bundle.influence_func),
                       mbar_grid=[0., .5, 1., 1.5, 2.], grid_points=1000, **settings)
            tracks = {"rm": raw} if "skipped" in raw else {k: raw[k] for k in ("rm", "sd")}
            results[key] = {k: v["post_average"] for k, v in tracks.items()}
            assert all(len(track["results"]) == 5 for track in results[key].values())
        print(tags[0][0], tags[-1][0], len(tags), "SA callers", sum(sa for _, sa in tags),
              "intervals per input", list(tracks), 5, flush=True)
        (folder/(digest+".json")).write_text(json.dumps({"callers": tags, "results": results}))


if __name__ == "__main__":
    check(directory(sys.argv[1]))
