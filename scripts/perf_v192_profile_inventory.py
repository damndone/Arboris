"""Build R00's source inventory from the exact tracked checkout and verified raw captures."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import re
import subprocess
import sys

from perf_evidence import digest, read_records

ROOT = Path(__file__).resolve().parents[1]
HISTORICAL = "perf-evidence/default-ols-profile-da7df3f3-20261029/profile.json"
MODEL_EXTENSIONS = {
    "anova": "R3", "multiple_comparisons": "R3", "nonparametric": "R3",
    "binary_models": "R4", "count_regression": "R4", "glm_extensions": "R4", "iv_gmm": "R4",
    "linear_mixed_effects": "R5", "survival_analysis": "R5", "v186_model_families": "R5",
}
ROOT_COMPUTE = {
    "artifacts": "python", "canonical": "R1", "cleaning": "R2", "design_precheck": "R4",
    "export_writers": "R1", "exports": "python", "formula_terms": "R4", "goodman_bacon_ref": "reference",
    "imputation": "extension", "ingestion": "R1", "measurement": "R3", "merge": "R2",
    "metadata": "R1", "model_terms": "R4", "network_analysis": "extension",
    "prediction": "extension", "profiling": "R3", "tabular_io": "R1", "user_missing": "R1",
    "validation": "R1", "variable_roles": "R3", "visualization": "extension",
}


def disposition(path):
    parts = Path(path).parts
    if parts[0] == "native":
        return "native"
    names = parts[2:]
    stem = Path(names[-1]).stem
    if names[0] == "engine":
        if stem == "honest_did_adapter" or names[1:] == ("packs", "linear_mixed_effects", "postestimation.py"):
            return "mixed"
        if len(names) > 3 and names[1] == "packs":
            return MODEL_EXTENSIONS.get(names[2], "extension")
        if names[1:2] == ("stages",):
            if any(word in stem for word in ("statistics", "test")):
                return "R3"
            return "python"  # workflow boundary; calls to numerical owners get separate file rows
        if stem.startswith(("cs_", "sa_", "dcdh", "did_", "honest_did", "goodman_bacon", "event_study", "highs_")):
            return "R5"
        if stem.startswith(("iv_", "panel_", "inference_", "fit_")):
            return "R4"
        return "extension" if names[1] == "replicate_combine" else "python"
    if names[0] == "econometrics":
        if stem in {"specs", "optional_deps", "__init__"}:
            return "python"
        return "R4"
    if names[0] == "contracts" and stem == "inference_kernel":
        return "R4"
    if names[0] == "services" and stem in {"iv_ar", "lmm_coefficients"}:
        return "mixed" if stem == "iv_ar" else "R5"
    if names[0] == "survey":
        return "R5"
    if names[0] in {"data_operations", "data_operation_catalog.py", "data_operation_registry.py"}:
        return "R2"
    if names[0] == "analysis_loop" and stem == "fingerprints":
        return "R1"
    if names[0] == "services" and stem in {"data_export", "dataset_view", "uploaded_file"}:
        return "R1"
    if names[0] in {"checks", "statistical_exploration_compute.py"} or stem.startswith("statistical_test"):
        return "R3"
    if len(names) == 1:
        if stem.startswith("native_"):
            return "abi"
        if stem.startswith("statistical_exploration"):
            return "R3"
        return ROOT_COMPUTE.get(stem, "python")
    if names[0] == "estimation_engine":
        return "R4"
    if names[0] in {"postestimation", "predictive_research", "diagnostic_preview"}:
        return "extension"
    return "python"


def python_imports(tree):
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "import_module" and node.args and isinstance(node.args[0], ast.Constant)
              and isinstance(node.args[0].value, str)):
            names.add(node.args[0].value.split(".")[0])
    return sorted(names - sys.stdlib_module_names - {"", "__future__", "workbench"})


def file_role(path, tree, decision):
    if tree is None:
        return "原生源码"
    if path.stem == "__init__" and not any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                                           for node in tree.body):
        return "模块入口/加载"
    if "contracts" in path.parts and path.stem != "inference_kernel":
        return "契约/投影"
    if decision in {"python", "mixed", "abi", "extension", "reference"}:
        return {"python": "Python 编排/边界", "mixed": "编排含数值库调用", "abi": "原生 ABI/构建",
                "extension": "扩展计算/适配", "reference": "独立 Python 对照"}[decision]
    if path.stem in {"errors", "specs", "registry", "types"} or path.stem.endswith(("_spec", "_registry")):
        return "配置/登记"
    return "数值计算/适配"


def inventory(root):
    files = subprocess.check_output(["git", "ls-files", "-z", "--", "backend/workbench", "native"], cwd=root)
    rows = {}
    for relative in files.decode().split("\0"):
        path = root / relative
        tree = None
        if relative.startswith("backend/") and path.suffix == ".py":
            tree = ast.parse(path.read_text())
            imports = python_imports(tree)
        elif relative.startswith("native/") and path.suffix in {".rs", ".cpp", ".hpp", ".c", ".h"}:
            if path.stem == "tests" or path.stem.endswith("_tests"):
                continue
            manifest = root / "native" / Path(relative).parts[1] / "Cargo.toml"
            if manifest.exists():
                import tomllib
                imports = sorted(tomllib.loads(manifest.read_text()).get("dependencies", {}))
            else:
                # Keep direct system/standard and third-party header names visible.
                imports = sorted(set(re.findall(r'^\s*#\s*include\s*<([^>]+)>', path.read_text(), re.M)))
        else:
            continue
        decision = disposition(relative)
        if decision == "python" and set(imports) & {"numpy", "pandas", "scipy", "linearmodels", "statsmodels", "pyarrow"}:
            decision = "mixed"
        rows[relative] = {"sha256": digest(path), "decision": decision, "role": file_role(Path(relative), tree, decision),
                          "imports": imports}
    return rows


def historical_modules(current, old):
    historical_sha = old["metadata"]["source_sha256"]
    totals = Counter()
    for entry in old["functions"]:
        filename = entry["file"]
        if "/backend/workbench/" not in filename:
            continue
        name = "backend/workbench/" + filename.split("/backend/workbench/", 1)[1]
        if name in current and name in historical_sha and current[name]["sha256"] == historical_sha[name]:
            totals[name] += entry["self_s"]
    return dict(totals)


def valid_cpu(sample):
    try:
        main, others = sample["main_self_cpu_s"].values(), sample["service_self_cpu_s"].values()
        owner, process = sample["main_thread_cpu_s"], sample["process_cpu_s"]
        numbers = [*main, *others, owner, process]
        return (all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in numbers)
                and sum(main) <= owner <= process and sum(main) + sum(others) <= process
                and sample["attribution_errors"] == [])
    except (AttributeError, KeyError, TypeError):
        return False


def collect_cases(campaign, inputs):
    captured, failures = {}, {}
    for record in read_records(campaign / "measurements.jsonl"):
        case, metadata = record["record_id"], record["metadata"]
        path = campaign / f"{case}.json"
        sample = json.loads(path.read_text())
        if (digest(path) != metadata["raw_profile_sha256"] or sample["commit"] != inputs["commit"]
                or metadata["commit"] != inputs["commit"] or sample["case"] != case):
            raise ValueError(f"{case}: capture identity differs")
        expected_input = inputs["inputs"][inputs["cases"][case]["source"]]["sha256"]
        if sample["input_sha256"] != expected_input or metadata["input_sha256"] != expected_input:
            raise ValueError(f"{case}: case input differs")
        host = json.loads((campaign / f"{case}-host.json").read_text())
        host_digest = digest(campaign / f"{case}-host.jsonl")
        if not host["valid"] or host_digest != host["sha256"] or host_digest != metadata["host_trace_sha256"]:
            failures[case] = "incomplete host coverage"
        elif not valid_cpu(sample):
            failures[case] = "CPU attribution absent or violates conservation"
        elif sample["status"] != "completed":
            failures[case] = sample["error"]
        else:
            captured[case] = sample
    for missing in set(inputs["cases"]) - captured.keys() - failures.keys():
        failures[missing] = "registered case has no journal"
    return captured, failures


def summary(campaign, historical_root, product_root, supplements=()):
    rows = inventory(product_root)
    profile = historical_root / HISTORICAL
    old = json.loads(profile.read_text())
    registered = json.loads((historical_root / "perf-inputs/ols/source.json").read_text())
    if old["metadata"]["input_sha256"] != registered["sha256"] or not old["metadata"]["source_unchanged"]:
        raise ValueError("historical profile registration mismatch")
    older = historical_modules(rows, old)
    inputs = json.loads((campaign / "registration.json").read_text())
    for name, trees in inputs["product_trees"].items():
        tree = subprocess.check_output(["git", "rev-parse", f"HEAD:{name}"], cwd=product_root, text=True).strip()
        if tree != trees["measured"] or tree != trees["release"]:
            raise ValueError(f"{name} differs from measured release. Render using the recorded checkout.")
    captured, failures = collect_cases(campaign, inputs)
    components = {}
    for source in supplements:
        reg = json.loads((source / "registration.json").read_text())
        if reg["product_trees"] != inputs["product_trees"] or reg["input_release"] != inputs["input_release"]:
            raise ValueError("component product trees differ")
        extra_cases, missed = collect_cases(source, reg)
        if captured.keys() & extra_cases.keys():
            raise ValueError("duplicate successful case attribution across sources")
        captured.update(extra_cases)
        failures.update(missed)
        for name in extra_cases:
            failures.pop(name, None)
        components[source.name] = {"registration_sha256": digest(source / "registration.json"),
                                   "journal_sha256": digest(source / "measurements.jsonl"),
                                   "accepted": sorted(extra_cases), "failures": missed}
    lmm = campaign / "lmm-host"
    extra = None
    if (lmm / "lmm-host.json").is_file():
        raw = json.loads((lmm / "lmm-host.json").read_text())
        reg = json.loads((lmm / "registration.json").read_text())
        host = json.loads((lmm / "host.json").read_text())
        records = read_records(lmm / "measurements.jsonl")
        sealed = json.loads((lmm / "sealed.json").read_text())
        if (all((lmm / name).is_file() and digest(lmm / name) == sha for name, sha in sealed["sha256"].items())
                and raw["status"] == "completed" and valid_cpu(raw) and host["valid"]
                and digest(lmm / "host.jsonl") == host["sha256"] and reg["product_trees"] == inputs["product_trees"]
                and len(records) == 1 and records[0]["record_id"] == "lmm-host"
                and all(raw.get(k) == v for k, v in records[0]["metadata"].items())
                and raw["input_sha256"] == reg["input"]["sha256"] and raw["commit"] == reg["commit"]
                and raw["file_count"] == records[0]["file_count"] == sealed["files"]
                and raw["project_bytes"] == records[0]["tree_bytes"] == sealed["bytes"]
                and raw["test_status"] == "passed" and raw["execution_profile"] == "local_contained"
                and raw["containment_evidence"] == "local_startup_canary"):
            captured["lmm-host"] = raw
            extra = {"profile_sha256": digest(lmm / "lmm-host.json"), "journal_sha256": digest(lmm / "measurements.jsonl")}
        else:
            failures["lmm-host"] = "invalid admission or diagnostic provenance"
    for path, row in rows.items():
        row["service_self_cpu_s"] = {name: data["service_self_cpu_s"][path] for name, data in captured.items()
                                     if path in data["service_self_cpu_s"]}
        row["main_self_cpu_s"] = {name: data["main_self_cpu_s"][path] for name, data in captured.items()
                                  if path in data["main_self_cpu_s"]}
        row["sampled_live_bytes"] = {name: data["sampled_live_bytes"][path] for name, data in captured.items()
                                     if path in data["sampled_live_bytes"]}
        row["inherited_self_elapsed_s"] = older.get(path)
    return {"historical": {"path": HISTORICAL, "sha256": digest(profile), "commit": old["metadata"]["commit"],
                           "input_sha256": registered["sha256"]},
            "registration_sha256": digest(campaign / "registration.json"), "journal_sha256": digest(campaign / "measurements.jsonl"),
            "complete_cases": sorted(captured), "failed_cases": failures, "lmm": extra, "components": components, "rows": rows}


def highest(by_case, unit):
    if not by_case:
        return "—"
    case = max(sorted(by_case), key=by_case.get)
    value = by_case[case]
    return f"{value*1000:.3f} ({case})" if unit == "ms" else f"{value:,} ({case})"


def write_tables(report, out):
    print("# R00 逐源文件清单", file=out)
    print("\n每行是一份受版本控制的源文件。主 CPU 列是已通过来源核验、宿主采样和时钟守恒的工作流或组件中，最大的主线程独占 CPU 毫秒。各自的产品入口和输入见主报告。LMM 服务 CPU 列仅含该独立补测中新建的 Python 服务线程。内存列是分配现场在一次快照中可见的最大活字节，两列可以来自不同夹具。较早 OLS 列仅在本文件 SHA-256 一致时显示主线程独占墙钟毫秒。空格以 — 标记未归属。Python 的依赖列含直接、条件和类型检查导入。C++ 列含直接系统头。Rust 列为所属 crate 的直接依赖。逐用例的原值由同一命令的 JSON 输出保留。", file=out)
    print("\n文件职责按路径与模块定义归类。一次加载也可留下 CPU 和存活分配，逐个数值入口是否实际调用以主报告的用例为准。并列的最高值显示名称按字母排序最靠前的场景。", file=out)
    print("\n| 源文件 | 职责 | 去向 | 主 CPU ms（夹具） | LMM 服务 CPU ms | 活字节（夹具） | 旧 OLS ms | 直接依赖 |\n|---|---|---|---:|---:|---:|---:|---|", file=out)
    for path, row in sorted(report["rows"].items()):
        old = row["inherited_self_elapsed_s"]
        previous = "—" if old is None else f"{old*1000:.3f}"
        print(f"| `{path}` | {row['role']} | {row['decision']} | {highest(row['main_self_cpu_s'], 'ms')} | {highest(row['service_self_cpu_s'], 'ms')} | "
              f"{highest(row['sampled_live_bytes'], 'bytes')} | {previous} | {', '.join(row['imports']) or '—'} |", file=out)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--campaign", type=Path, required=True)
    cli.add_argument("--product-repo", type=Path, default=ROOT, help="checkout with the registered v1.9.1 product trees")
    cli.add_argument("--historical", type=Path, required=True, help="v1.9.1 local directory")
    cli.add_argument("--components", type=Path, action="append", default=[], help="repeat for individually retained component campaigns")
    cli.add_argument("--format", choices=("json", "markdown"), default="json")
    args = cli.parse_args()
    value = summary(args.campaign, args.historical, args.product_repo, args.components)
    if args.format == "markdown":
        write_tables(value, sys.stdout)
    else:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2))
