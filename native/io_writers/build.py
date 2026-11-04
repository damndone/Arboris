"""Build the output-encoder CPython extension with this interpreter's own toolchain.

    .venv/bin/python native/io_writers/build.py

No package installation and no runtime compiler: the product loader
(workbench.native_io) reads local/native-io, and without that build every
writer uses its Python reference. The extension is specific to this
interpreter ABI and platform; rebuild after changing Python.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sysconfig
import tempfile


def main() -> None:
    source = Path(__file__).resolve().with_name("io_writers.cpp")
    root = source.parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=root / "local/native-io")
    out = parser.parse_args().output_dir.resolve()
    allowed = ((root / "local").resolve(), Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve())
    if not any(out == path or path in out.parents for path in allowed):
        parser.error("build output must be under local/ or a temporary directory")
    out.mkdir(parents=True, exist_ok=True)
    binary = out / ("_arboris_io" + sysconfig.get_config_var("EXT_SUFFIX"))
    linker = sysconfig.get_config_var("LDCXXSHARED")
    if not linker:
        parser.error("this interpreter does not supply LDCXXSHARED")
    command = shlex.split(linker) + [
        "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-ffp-contract=off",
        "-I" + sysconfig.get_path("include"), str(source), "-o", str(binary),
    ]
    print(shlex.join(command), flush=True)
    subprocess.run(command, check=True)
    with binary.open("rb") as stream:
        binary_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    manifest = {"schema_version": 1, "abi_version": 1, "binary": str(binary), "binary_sha256": binary_sha256,
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "command": command}
    (out / "build-manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    print(json.dumps({"binary": str(binary), "bytes": binary.stat().st_size}))


if __name__ == "__main__":
    main()
