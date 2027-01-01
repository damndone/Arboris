"""Run local reference programs in a new private directory, keeping error logs off stdout."""

import os
from pathlib import Path
import shutil
import subprocess


def new_directory(name):
    os.umask(0o077)
    folder = Path(name).resolve()
    if not folder.is_relative_to(Path("local").resolve()):
        raise ValueError("Use a new directory under local/")
    folder.mkdir(exist_ok=False)
    return folder


def references(folder, name):
    stata = os.environ.get("WORKBENCH_STATA", "/Applications/Stata/StataMP.app/Contents/MacOS/stata-mp")
    for language, suffix, command in (("r", "R", ["Rscript", "--vanilla"]), ("stata", "do", [stata, "-b", "do"])):
        script = Path(__file__).with_name(name + "-reference." + suffix)
        shutil.copyfile(script, folder / script.name)
        with (folder / (language + ".log.txt")).open("xb") as log:
            process = subprocess.run([*command, script.name], cwd=folder, stdout=log, stderr=log, timeout=180)
        output = folder / (language + ".txt")
        if process.returncode or not output.is_file():
            raise RuntimeError(f"{language} did not finish. Inspect the private logs in {folder}.")
        lines = output.read_text().splitlines()
        if not lines or lines.pop() != "complete":
            raise RuntimeError(f"Incomplete {language} output in {folder}.")
        yield language, lines
