"""Run and verify a preregistered B02 round, retaining every completed numeric block."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import uuid

# Simulation resource settings, local to this standalone study process.
if __name__ == "__main__":
    for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[variable] = "1"

import numpy as np
import scipy
from threadpoolctl import threadpool_info, threadpool_limits

from .common import FIELDS, REASONS
from .study import simulate_block

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DESIGN = HERE / "design.json"
FLOOR = 5_000_000_000
RESERVE = 512 * 2**20
PILOT_CELLS = {11,16,18,22,46,52,54,56,58,60,62,64,66,70,72,74,76}


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle,"sha256").hexdigest()


def write_new(path, value):
    with path.open("x",encoding="utf-8") as stream:
        json.dump(value,stream,sort_keys=True,allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def log_append(path, value):
    with path.open("a",encoding="utf-8") as stream:
        stream.write(json.dumps(value,sort_keys=True,allow_nan=False)+"\n")
        stream.flush()
        os.fsync(stream.fileno())


def source_identity():
    files = sorted(HERE.glob("*.py"))+[DESIGN]
    return {str(p.relative_to(ROOT)):digest(p) for p in files}


def output_space(path):
    free = shutil.disk_usage(path).free
    if free < FLOOR + RESERVE:
        raise RuntimeError(f"disk floor and study reserve require {FLOOR+RESERVE} bytes; available {free}")
    return free


def historical_verifier_matches(registered, current):
    # Bind the whole archived B02 source manifest. Only the journal reader may differ.
    manifest = json.dumps(registered, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(manifest).hexdigest() != "f32d231709edacf5abb9a7ab6ec3455c39889c2612dfcf6da812568bdd509ef2":
        return False
    runner_path = "scripts/inference_sim/runner.py"
    return registered == {**current, runner_path: registered[runner_path]}


def initialize(root, mode, *, verifying=False):
    plan = json.loads(DESIGN.read_text())
    root.mkdir(parents=True,exist_ok=True)
    source = source_identity()
    versions = {"numpy":np.__version__, "scipy":scipy.__version__, "python":platform.python_version()}
    marker = root/"registration.json"
    if marker.exists():
        reg = json.loads(marker.read_text())
        same_source = reg["sources"] == source
        if verifying and not same_source:
            same_source = historical_verifier_matches(reg["sources"], source)
        if reg["mode"] != mode or not same_source or reg["versions"] != versions:
            raise RuntimeError("Existing round has different code, design, runtime, or formal/pilot mode")
    else:
        if any(p.name!="run.lock" for p in root.iterdir()):
            raise RuntimeError("Existing output lacks round registration")
        if mode=="formal":
            changed = subprocess.check_output(["git","status","--porcelain"],cwd=ROOT,text=True)
            if changed.strip():
                raise RuntimeError("Formal simulation requires a committed sampler and clean source tree")
        reg = {"study":plan["study"],"mode":mode,"registered_utc":utc(),"sources":source,
               "versions":versions,"platform":platform.platform(),"argv":sys.argv,
               "commit":subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip(),
               "available_bytes":output_space(root),"fields":FIELDS,"refusal_codes":REASONS,
               "threadpools":threadpool_info(),"pid":os.getpid()}
        write_new(marker,reg)
    return plan


@contextmanager
def lock_round(root):
    root.mkdir(parents=True,exist_ok=True)
    with (root/"run.lock").open("a+") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def get_receipts(cell_root):
    journal = cell_root/"blocks.jsonl"
    if not journal.exists():
        return {}
    receipts = {}
    with journal.open("rb") as stream:
        for line in stream:
            entry = json.loads(line)
            block = entry["block"]
            path = cell_root/entry["file"]
            if block in receipts or not path.is_file() or path.stat().st_size!=entry["bytes"] or digest(path)!=entry["sha256"]:
                raise RuntimeError(f"Unverifiable block {cell_root.name}/{block}")
            receipts[block] = entry
    return receipts


def bernoulli(numerator, denominator):
    if not denominator:
        return {"count":int(numerator),"n":0,"rate":None,"mcse":None}
    rate = float(numerator/denominator)
    return {"count":int(numerator),"n":int(denominator),"rate":rate,
            "mcse":float(np.sqrt(rate*(1-rate)/denominator))}


def summarize(data):
    valid = data[:,6]==0
    n = int(valid.sum())
    covered = np.count_nonzero(valid & (data[:,2]<=data[:,4]))
    rejected = np.count_nonzero(valid & (data[:,2]>data[:,4]))
    power = np.count_nonzero(valid & (data[:,3]>data[:,4]))
    diag = data[np.isfinite(data[:,5]),5]
    return {"attempted":len(data),"refused":int((~valid).sum()),
            "reasons":{label:int(np.count_nonzero(data[:,6]==reason)) for reason,label in REASONS.items()
                       if (data[:,6]==reason).any()},
            "delivery":bernoulli(n,len(data)),"delivered_coverage":bernoulli(covered,len(data)),
            "coverage":bernoulli(covered,n),"size":bernoulli(rejected,n),"power":bernoulli(power,n),
            "median_diagnostic":float(np.median(diag)) if diag.size else None}


def outputs_for_cell(directory, cell, receipts, nblocks, block_size):
    if set(receipts)!=set(range(nblocks)):
        raise RuntimeError(f"Incomplete receipt set for {cell['id']}")
    methods = cell["methods"]
    arrays = {name:[] for name in methods}
    for block in range(nblocks):
        with np.load(directory/receipts[block]["file"],allow_pickle=False) as saved:
            if set(saved.files)!=set(methods):
                raise RuntimeError("Raw method fields disagree with plan")
            for method in methods:
                data = saved[method]
                if data.shape!=(block_size,len(FIELDS)) or data.dtype!=np.float64:
                    raise RuntimeError("Raw array schema disagrees with plan")
                arrays[method].append(data)
    return {method:summarize(np.vstack(chunks)) for method,chunks in arrays.items()}


def verify_cell(directory,cell,nblocks,block_size):
    receipts = get_receipts(directory)
    actual = outputs_for_cell(directory,cell,receipts,nblocks,block_size)
    result = json.loads((directory/"summary.json").read_text())
    if actual!=result["methods"] or digest(directory/"blocks.jsonl")!=result["journal_sha256"]:
        raise RuntimeError(f"Stored and recomputed results differ for {cell['id']}")
    return result


def run_cell(root,cell,mode,plan):
    directory = root/cell["id"]
    directory.mkdir(exist_ok=True)
    size = plan["block_size"]
    nblocks = 1 if mode=="pilot" else plan["repetitions"]//size
    if (directory/"summary.json").exists():
        return verify_cell(directory,cell,nblocks,size)
    start = time.monotonic()
    free = output_space(root)
    receipts = get_receipts(directory)
    for block in range(nblocks):
        if block in receipts:
            continue
        arrays = simulate_block(cell,block,size=size,pilot=mode=="pilot")
        if set(arrays)!=set(cell["methods"]):
            raise RuntimeError(f"Incomplete method list in block {block}")
        path = directory/f"{block:03d}-{uuid.uuid4().hex[:12]}.npz"
        with path.open("xb") as raw:
            np.savez_compressed(raw,**arrays)
            raw.flush()
            os.fsync(raw.fileno())
        receipt = {"block":block,"file":path.name,"bytes":path.stat().st_size,
                   "sha256":digest(path),"rows_per_method":size}
        log_append(directory/"blocks.jsonl",receipt)
        receipts[block] = receipt
    methods = outputs_for_cell(directory,cell,receipts,nblocks,size)
    result = {"cell":cell["id"],"seed":cell["seed"],"methods":methods,"completed_utc":utc(),
              "seconds_this_invocation":time.monotonic()-start,"raw_bytes":sum(x["bytes"] for x in receipts.values()),
              "journal_sha256":digest(directory/"blocks.jsonl"),"free_at_cell_start":free}
    write_new(directory/"summary.json",result)
    return result


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("action",choices=["pilot","formal","verify"])
    args.add_argument("root",type=Path)
    args.add_argument("--cells",nargs="*",type=int,default=[])
    options = args.parse_args()
    root = options.root.resolve()
    with lock_round(root), threadpool_limits(limits=1):
        mode = options.action
        if mode=="verify":
            mode = json.loads((root/"registration.json").read_text())["mode"]
        plan = initialize(root,mode,verifying=options.action=="verify")
        selected = set(options.cells) if options.cells else (PILOT_CELLS if mode=="pilot" else set(range(1,len(plan["cells"])+1)))
        if not selected.issubset(set(range(1,len(plan["cells"])+1))):
            raise ValueError("Unknown cell id")
        if mode=="pilot" and not selected.issubset(PILOT_CELLS):
            raise ValueError("Pilot is restricted to one preregistered representative per family")
        start = time.monotonic()
        for i,cell in enumerate(plan["cells"],1):
            if i not in selected:
                continue
            if options.action=="verify":
                nblocks = 1 if mode=="pilot" else plan["repetitions"]//plan["block_size"]
                result = verify_cell(root/cell["id"],cell,nblocks,plan["block_size"])
            else:
                try:
                    result = run_cell(root,cell,mode,plan)
                except BaseException as err:
                    log_append(root/"run.jsonl",{"utc":utc(),"cell":cell["id"],"failure":str(err)})
                    raise
                log_append(root/"run.jsonl",{"utc":utc(),"cell":cell["id"],"summary_sha256":digest(root/cell["id"]/"summary.json")})
            print(f"{cell['id']} {result['raw_bytes']} B {result['seconds_this_invocation']:.3f} s",flush=True)
        print(f"{options.action}: {len(selected)} cells verified or recorded in {time.monotonic()-start:.2f} s")


if __name__=="__main__":
    main()
