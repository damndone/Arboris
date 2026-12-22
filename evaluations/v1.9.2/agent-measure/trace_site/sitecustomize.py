"""Record which source lines of one checkout run in this process, once per line, through sys.monitoring.

Active only when CODE_USAGE_OUT names a folder and CODE_USAGE_PREFIX names the source root to watch. Each line
fires once and is then disabled, so the cost after warm-up is near zero. At exit the process writes
``<pid>.json`` mapping each watched file to its executed lines. Nothing in the product is patched.

This file shadows the interpreter's own ``sitecustomize`` (Homebrew's rewrites the prefixes that the native build
manifests record), so it runs that one first, unchanged.
"""

import atexit
import importlib.util
import json
import os
import sys


def _run_shadowed_sitecustomize():
    here = os.path.dirname(os.path.abspath(__file__))
    for entry in sys.path:
        candidate = os.path.join(entry or os.getcwd(), "sitecustomize.py")
        if os.path.dirname(os.path.abspath(candidate)) != here and os.path.isfile(candidate):
            spec = importlib.util.spec_from_file_location("_shadowed_sitecustomize", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return candidate
    return None


_SHADOWED = _run_shadowed_sitecustomize()

_OUT = os.environ.get("CODE_USAGE_OUT")
_PREFIX = os.environ.get("CODE_USAGE_PREFIX")

if _OUT and _PREFIX and hasattr(sys, "monitoring"):
    _monitoring = sys.monitoring
    _TOOL = _monitoring.COVERAGE_ID
    _hits: dict[str, set[int]] = {}
    _watched: dict[str, bool] = {}

    def _on_line(code, line):
        name = code.co_filename
        watched = _watched.get(name)
        if watched is None:
            watched = _watched[name] = name.startswith(_PREFIX)
        if watched:
            _hits.setdefault(name, set()).add(line)
        return _monitoring.DISABLE

    def _write():
        os.makedirs(_OUT, exist_ok=True)
        path = os.path.join(_OUT, f"{os.getpid()}.json")
        payload = {"argv": sys.argv[:3], "files": {name: sorted(lines) for name, lines in _hits.items()}}
        with open(path, "w") as stream:
            json.dump(payload, stream)

    _monitoring.use_tool_id(_TOOL, "code-usage")
    _monitoring.register_callback(_TOOL, _monitoring.events.LINE, _on_line)
    _monitoring.set_events(_TOOL, _monitoring.events.LINE)
    atexit.register(_write)
