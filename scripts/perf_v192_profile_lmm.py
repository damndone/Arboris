"""Measure the original host LMM oracle's real HTTP admission fixture; no alternate execution path."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import resource
import sys
import tarfile

from perf_evidence import append_record, archive_verified, digest, read_records, snapshot, verify_tree_records
from perf_host import monitored_worker, require_idle
from perf_v192_profile import ROOT, RELEASE, git, host_preflight, observation, product_identity, registered_input, write_new
from perf_v192_profile_inventory import valid_cpu

NODE = "tests/test_admission_oracle_linear_mixed_effects.py::test_coefficients_and_standard_errors_match_r"
SOURCE = "tests/fixtures/admission/linear_mixed_effects/data.csv"


def children_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def seal_fixture(out):
    """Confirm the original archive covers every regular file and retain the finished pytest tree."""
    out = out.resolve()
    active, sealed = out / "active", out / "completed-pytest"
    ledger = out / "measurements.jsonl"
    records = read_records(ledger)
    if len(records) != 1:
        raise ValueError("one completed LMM project required")
    record = records[0]
    relative_project = Path(record["tree"]).relative_to(active)
    expected = {item["path"]: (item["size"], item["sha256"]) for item in record["files"]}
    archive = out / "representatives/v191-diagnostic-lmm-host.tar.gz"
    received = {}
    with tarfile.open(archive, "r:gz") as stream:
        for member in stream:
            if not member.isfile() or member.name in received:
                raise ValueError("invalid or duplicate archive member")
            with stream.extractfile(member) as contents:
                received[member.name] = (member.size, hashlib.file_digest(contents, "sha256").hexdigest())
    if received != expected or sealed.exists() and active.exists():
        raise ValueError("archive differs from journal or competing active directories")
    current = sealed if sealed.exists() else active
    remaining, links = {}, {}
    for path in current.rglob("*"):
        if path.is_symlink():
            links[str(path.relative_to(current))] = str(path.readlink())
        elif path.is_file():
            remaining[str(path.relative_to(current / relative_project))] = (path.stat().st_size, digest(path))
    if remaining != expected:
        raise ValueError("retained test directory differs from the archived project")
    if current == active:
        active.rename(sealed)
    index = {"completed_tree": str(sealed), "journal_tree": record["tree"], "project": str(relative_project),
             "files": len(expected), "bytes": record["tree_bytes"], "pytest_convenience_links": links,
             "sha256": {str(p.relative_to(out)): digest(p) for p in
                        [ledger, archive, out / "lmm-host.json", out / "registration.json",
                         out / "host.json", out / "host.jsonl", out / "pytest.log"]}}
    target = out / "sealed.json"
    if target.exists():
        if json.loads(target.read_text()) != index:
            raise ValueError("sealed LMM evidence index differs")
    else:
        write_new(target, index)
    return index


def worker(out):
    import pytest

    registration = json.loads((out / "registration.json").read_text())
    output = {}

    class Observer:
        @pytest.hookimpl(wrapper=True)
        def pytest_runtest_setup(self, item):
            before = children_cpu()
            with observation(service_threads=True) as measured:
                result = yield
            output.update(measured, waited_children_cpu_s=children_cpu()-before)
            return result

        @pytest.hookimpl(wrapper=True)
        def pytest_runtest_makereport(self, item, call):
            report = yield
            if report.when == "call":
                kernel, packet, run = item.funcargs["fitted"]
                project = run.parent.parent
                manifest = json.loads((run / "run_manifest.json").read_text())
                metadata = {"case": "lmm-host", "commit": registration["commit"],
                            "input_source": str(ROOT / SOURCE), "input_sha256": registration["input"]["sha256"],
                            "seconds": output["elapsed_s"], "ru_maxrss": output["ru_maxrss"],
                            "tracemalloc_peak_bytes": output["traced_peak_bytes"],
                            "principal": {"nobs": kernel["nobs"], "param_names": kernel["param_names"],
                                          "params": kernel["params"], "converged": packet["converged"]},
                            "execution_profile": manifest["execution_profile"],
                            "containment_evidence": manifest["containment_evidence"], "test_status": report.outcome}
                outputs = snapshot(project, record_id="lmm-host", metadata=metadata, kind="workflow_run",
                                   registered_input=(ROOT / SOURCE, registration["input"]["sha256"]))
                append_record(out / "measurements.jsonl", outputs)
                records = read_records(out / "measurements.jsonl")
                verify_tree_records(project, records)
                archive_verified(project, out / "representatives/v191-diagnostic-lmm-host.tar.gz", outputs["files"])
                output.update(metadata, project_bytes=outputs["tree_bytes"], file_count=outputs["file_count"])
            return report

    code = pytest.main(["-q", "-p", "no:cacheprovider", "--basetemp", str(out / "active"), NODE],
                       plugins=[Observer()])
    output.update(status="completed" if not code and valid_cpu(output) else "failed")
    write_new(out / "lmm-host.json", output)
    return int(output["status"] != "completed")


def campaign(out):
    out = out.resolve()
    require_idle()
    host = host_preflight(out.parent)
    product = product_identity()
    out.mkdir(exist_ok=False)
    expected = hashlib.sha256(git("show", f"{RELEASE}:{SOURCE}")).hexdigest()
    write_new(out / "registration.json", {**product, "input_release": RELEASE, "input": registered_input(ROOT/SOURCE, expected),
              "source": SOURCE, "command": NODE, "host": host, "collector_sha256": {p.name: digest(p) for p in
              (Path(__file__), Path(__file__).with_name("perf_v192_profile.py"), Path(__file__).with_name("perf_v192_profile_inventory.py"))},
              "time_acceptance_eligible": False,
              "execution_profile": "The original pytest fixture selects local_contained, runs the production canary, then restores the previous profile."})
    code, stdout, stderr, host = monitored_worker([sys.executable, __file__, "worker", "--out", str(out)],
                                                out / "host.jsonl", cwd=ROOT, timeout=100)
    (out / "pytest.log").write_text(stdout + stderr)
    write_new(out / "host.json", host)
    if not host["valid"] or code:
        raise RuntimeError("LMM admission or observation failed; the trace and run are retained")
    seal_fixture(out)
    print(stdout, end="")
    return 0


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("run", "worker", "seal"))
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if args.action == "seal":
        print(json.dumps(seal_fixture(args.out), indent=2))
    else:
        raise SystemExit(campaign(args.out) if args.action == "run" else worker(args.out))
