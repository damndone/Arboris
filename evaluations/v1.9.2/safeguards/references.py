"""Private, offline reference output with an explicit completion marker per program."""
import os
from pathlib import Path
import shutil
import subprocess


def compare(folder, study):
    stata = os.environ.get("WORKBENCH_STATA", "/Applications/Stata/StataMP.app/Contents/MacOS/stata-mp")
    programs = (("R", "R", ["Rscript", "--vanilla"]), ("Stata", "do", [stata, "-b", "do"]))
    for name, extension, command in programs:
        source = Path(__file__).with_name(f"{study}.{extension}")
        target = folder / source.name
        output = folder / (name + ".txt")
        if target.exists() or output.exists():
            raise ValueError("Use a fresh reference directory.")
        shutil.copyfile(source, target)
        with (folder / (name + ".console")).open("xb") as private:
            subprocess.run([*command, source.name], cwd=folder, stdout=private, stderr=private, check=True, timeout=240)
        rows = output.read_text().splitlines()
        if not rows or rows.pop() != "complete":
            raise RuntimeError(f"{name} did not finish. Check its private log.")
        result = {}
        for row in rows:
            key, *values = row.split()
            assert key not in result and values
            result[key] = values
        yield name, result


def directory(path):
    os.umask(0o077)
    folder = Path(path).resolve()
    if not folder.is_relative_to(Path("local").resolve()):
        raise ValueError("Choose a fresh directory under local/.")
    folder.mkdir(exist_ok=False)
    return folder
