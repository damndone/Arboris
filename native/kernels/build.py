"""Explicitly build the Rust kernels; no installation and no runtime compiler.

    .venv/bin/python native/kernels/build.py

The product loader reads local/native-kernels. Without that build it uses the Python path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    here = Path(__file__).resolve().parent
    root = here.parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=root/'local/native-kernels')
    out = parser.parse_args().output_dir.resolve()
    allowed = ((root/'local').resolve(), Path(tempfile.gettempdir()).resolve(), Path('/tmp').resolve())
    if not any(out == path or path in out.parents for path in allowed):
        parser.error('build output must be under local/ or a temporary directory')
    sources = sorted(here.glob('src/*.rs'))+[here/'Cargo.toml', here/'Cargo.lock']
    command = ['cargo', 'build', '--release', '--locked', '--target-dir', str(out/'target'),
               '--manifest-path', str(here/'Cargo.toml')]
    subprocess.run(command, check=True)
    built = out/'target/release'/next(path.name for path in (out/'target/release').glob('libarboris_kernels.*')
                                      if path.suffix in {'.dylib', '.so', '.dll'})
    binary = out/built.name
    shutil.copy2(built, binary)
    manifest = {'schema_version': 1, 'abi_version': 1, 'binary': str(binary), 'binary_sha256': digest(binary),
                'sources': {str(path.relative_to(here)): digest(path) for path in sources}, 'command': command}
    (out/'build-manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2)+'\n')
    print(json.dumps({'binary': str(binary), 'bytes': binary.stat().st_size}))


if __name__ == '__main__':
    main()
